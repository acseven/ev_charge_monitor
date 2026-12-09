"""Privacy patterns (R7, R14): no personal or local data in files, commits or PR text.

Shared by tests/test_privacy.py and .github/workflows/privacy.yml. Stdlib only.
Rules in README.md and CONTEXT.md, section "Privacy".

    python3 scripts/privacy_scan.py               # scan the git-tracked files
    python3 scripts/privacy_scan.py --stdin NAME  # scan stdin, report it as NAME
    python3 scripts/privacy_scan.py --commits BASE HEAD  # commit messages of BASE..HEAD

A report gives the place and the pattern name only, never the matched text (CI logs are public).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
SKIP = {"uv.lock"}  # generated: hashes and URLs only

# Documented generic placeholders and test ids; any other id of these domains is a hit.
ALLOWED_IDS = {
    "device_tracker.car",
    "device_tracker.<car>",
    "person.driver",  # test tracker of the person domain (import schema)
    "mobile_app_<device>",
    "notify.mobile_app_<device>",
    "notify.mobile_app_*",
    "mobile_app_*",
    "mobile_app_notification_action",  # HA event type
    "mobile_app_",  # prefix filter of the notify target list
    "mobile_app_phone",  # test notify target
    "sensor.car_power",
    "sensor.car_soc",
    "sensor.car_status",
    "sensor.car_location",
    "sensor.car_plug",
    "sensor.car_time_to_full",
    "sensor.old_car_status",
    "sensor.example_power",
    "sensor.example_status",
    "sensor.price",
    "sensor.p",
    "sensor.x",
    "binary_sensor.x",
    "zone.home",  # HA default zone
    "zone.office",
    "zone.*",
    "zone.entity_id",  # attribute of a zone state in code
}
# Generic ids of the R37 prototype dashboard (prototype/): a "Car" vehicle, "Home" and "Office".
ALLOWED_IDS |= {
    "binary_sensor.car_charging",
    "sensor.car_charge_eta",
    "sensor.car_contract_km_forecast_90_day_pace",
    "sensor.car_contract_km_left",
    "sensor.car_contract_km_used",
    "sensor.car_cost_this_month",
    "sensor.car_energy_this_month",
    "sensor.car_forecast_excess_cost",
    "sensor.car_forecast_excess_km",
    "sensor.car_max_km_per_day",
    "sensor.car_session_cost",
    "sensor.car_session_duration",
    "sensor.car_session_energy",
    "sensor.car_session_soc_gained",
    "sensor.car_source_status",
    "sensor.home_cost_this_month",
    "sensor.home_energy_this_month",
    "sensor.home_sessions_this_month",
    "sensor.office_cost_this_month",
    "sensor.office_divergent_sessions_this_month",
    "sensor.office_energy_this_month",
    "sensor.office_losses_this_month",
    "sensor.office_meter_energy_this_month",
    "sensor.office_sessions_this_month",
    "sensor.office_sessions_to_complete",
}
ALLOWED_HOSTS = {"zone.home"}

# Top-level modules of the homeassistant package: imports, not hosts.
_HA_MODULES = (
    "auth|backports|backup_restore|block_async_io|block_shared_serial|bootstrap|brands|"
    "components|config|config_entries|const|core|core_config|data_entry_flow|exceptions|"
    "generated|helpers|loader|requirements|runner|scripts|setup|util|io"  # io: public site
)
_HEX = "[0-9a-fA-F]"


def _plate(sep: str) -> str:
    """PT plate forms: two separators (each one of ``sep``) or none ("HA 2026" is not a plate)."""
    ab, nn = "[A-Z]{2}", r"\d{2}"
    forms = [(nn, ab, nn), (ab, nn, ab), (nn, nn, ab), (ab, nn, nn)]
    return r"\b(?:" + "|".join(f"{a}(?:{sep}{b}{sep}|{b}){c}" for a, b, c in forms) + r")\b"


# Upper case: a dash or a space; any case: dashes only (with spaces, prose would match).
_WRAP = r"(?:[ \t]*\r?\n\s*[\w-]+)*"  # a JWT segment can be wrapped at line ends

PATTERNS: dict[str, re.Pattern[str]] = {
    "ipv4": re.compile(
        r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\w.])"
    ),
    # Full form, or compressed with a first group of 3-4 hex digits; times and slices
    # (hh:mm:ss, s[1::2]) do not match.
    "ipv6": re.compile(
        rf"(?<![\w:])(?:(?:{_HEX}{{1,4}}:){{7}}{_HEX}{{1,4}}"
        rf"|{_HEX}{{3,4}}(?::{_HEX}{{1,4}}){{0,5}}::(?:{_HEX}{{1,4}}(?::{_HEX}{{1,4}}){{0,5}})?)"
        r"(?![\w:])"
    ),
    # Not an address: a noreply domain, or an image scale suffix (icon@2x.png) with nothing after.
    "email": re.compile(
        r"[\w.+-]{1,64}@(?!users\.noreply\.github\.com|anthropic\.com\b"
        r"|\d+x\.(?:png|jpe?g|webp|svg)(?![\w.-]))[\w-]+(?:\.[\w-]+)+"
    ),
    "vin": re.compile(
        r"\b(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])(?=[A-HJ-NPR-Z0-9]*\d)[A-HJ-NPR-Z0-9]{17}\b"
    ),
    "pt_plate": re.compile(_plate("[- ]") + "|(?i:" + _plate("-") + ")"),
    "latlon": re.compile(r"-?\b\d{1,3}\.\d{4,}\s*,\s*-?\d{1,3}\.\d{4,}\b"),
    "lat_or_lon": re.compile(
        r"\b(?:latitude|longitude|lat|lon|lng)[\"']?\s*[:=]\s*-?\d{1,3}\.\d{3,}"
    ),
    "jwt": re.compile(rf"eyJ[\w-]{{10,}}{_WRAP}(?:\s*\.\s*[\w-]+{_WRAP}){{2}}"),
    "github_token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,})"),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*KEY-----"),
    # A literal value only: quoted, or a bare word with a digit or a symbol; not a variable,
    # a call, a placeholder (<x>, ${x}) or a mask.
    "secret": re.compile(
        r"(?i)(?<![a-z0-9])(?:api[_-]?key|password|passwd|token|client_secret|secret)"
        r"[\"']?\s*[:=]\s*(?:([\"'])[^\"'\s<>{}$*]{4,}\1"
        r"|(?=[^\s,;)]*[\d!@#%^&+/~-])[^\s\"'<>{}$*()\[\],;.]{4,}(?=[\s,;)]|$))"
    ),
    "local_path": re.compile(r"/(?:Users|Volumes|home)/[\w.-]|(?<![\w~/])~/[\w.-]"),
    "hostname": re.compile(
        r"\b[\w-]{1,63}\.(?:lan|local|home|internal)\b(?![.-])"
        r"|\b[\w-]{1,63}\.(?:ui\.)?nabu\.casa\b|\b[\w-]{1,63}\.duckdns\.org\b"
        r"|\b[\w-]{1,63}\.ts\.net\b"
        rf"|\bhomeassistant\.(?!(?:{_HA_MODULES})\b)[a-z][\w-]*"
        r"|:"
        r"8123\b"  # HA port; split so this line is not a hit
    ),
    "ha_id": re.compile(
        r"(?:notify\.)?mobile_app_[\w<>*]*"
        r"|(?<![\w.])(?:device_tracker|person|sensor|binary_sensor|zone)\.(?!py\b)[\w<>*]+"
    ),
}
_ALLOWED = {"ha_id": ALLOWED_IDS, "hostname": ALLOWED_HOSTS}


def find(text: str) -> list[tuple[str, str, int]]:
    """(pattern name, match, line) for every hit not on an allow-list."""
    hits = []
    for name, pattern in PATTERNS.items():
        for m in pattern.finditer(text):
            if m.group(0) not in _ALLOWED.get(name, ()):
                hits.append((name, m.group(0), text.count("\n", 0, m.start()) + 1))
    return hits


def tracked() -> list[Path]:
    """Git-tracked files, except SKIP."""
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout.decode()
    return [ROOT / p for p in out.split("\0") if p and p not in SKIP]


def scan_files() -> list[tuple[str, str, str, int]]:
    """(path, pattern name, match, line) for every tracked text file."""
    hits = []
    for path in tracked():
        try:
            text = path.read_text()
        except UnicodeDecodeError, FileNotFoundError:
            continue  # binary or deleted in the working tree
        hits += [(path.relative_to(ROOT).as_posix(), *h) for h in find(text)]
    return hits


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout


def commit_messages(base: str, head: str) -> str:
    """Messages of base..head; the full history of head when base is empty, zero or unknown.

    An unknown head raises: a failed git call must never pass as an empty scan.
    """
    _git("rev-parse", "--verify", "--quiet", f"{head}^{{commit}}")
    try:
        _git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
        rev = f"{base}..{head}" if base.strip("0") else head
    except subprocess.CalledProcessError:
        print(f"privacy: base {base!r} not found, scanning the full history", file=sys.stderr)
        rev = head
    return _git("log", "--format=%B", rev)


def main(argv: list[str]) -> int:
    if argv[:1] == ["--stdin"] and len(argv) == 2:
        hits = [(argv[1], *h) for h in find(sys.stdin.read())]
    elif argv[:1] == ["--commits"] and len(argv) == 3:
        try:
            text = commit_messages(argv[1], argv[2])
        except subprocess.CalledProcessError as err:
            print(f"privacy: git failed, nothing scanned: {' '.join(err.cmd)}", file=sys.stderr)
            return 2
        hits = [("commits", *h) for h in find(text)]
    elif not argv:
        hits = scan_files()
    else:
        print(__doc__, file=sys.stderr)
        return 2
    for place, name, _, line in hits:
        print(f"{place}:{line}: {name}")  # never the match itself
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
