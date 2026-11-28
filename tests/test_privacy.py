"""Privacy guard (R7, R14): no personal or local data in git-tracked text files.

The patterns live in scripts/privacy_scan.py (CI uses them on commits and PR text too).
This file is scanned as well: each sample is built from two fragments, so no sample is a hit
in the source text.
"""

from __future__ import annotations

import subprocess
import time

import pytest

from scripts.privacy_scan import ROOT, commit_messages, find, scan_files, tracked


@pytest.mark.parametrize(
    ("head", "tail", "name"),
    [
        ("host 192.168", ".1.20 ok", "ipv4"),
        ("addr fe80:", ":1c2:3d4", "ipv6"),
        ("addr 2001:db8:85a3:0:0:8a2e:", "370:7334", "ipv6"),
        ("mail someone@", "example.org", "email"),
        ("mail a@", "2x.com", "email"),
        ("mail a@", "2x.png.example.org", "email"),
        ("vin WVWZZZ1KZ", "AW000001", "vin"),
        ("plate 12-A", "B-34", "pt_plate"),
        ("plate AB-1", "2-CD", "pt_plate"),
        ("plate 12-3", "4-AB", "pt_plate"),
        ("plate AB-1", "2-34", "pt_plate"),
        ("plate 12A", "B34", "pt_plate"),
        ("plate AB 1", "2 CD", "pt_plate"),
        ("plate aa-1", "2-bb", "pt_plate"),
        ("plate AA-1", "2 BB", "pt_plate"),
        ("plate 12a", "b34", "pt_plate"),
        ("at 12.3456, ", "-65.4321", "latlon"),
        ("latitude: 12", ".34567", "lat_or_lon"),
        ('"longitude": -65', ".4321", "lat_or_lon"),
        ('"lat": 12', ".345", "lat_or_lon"),
        ("lon=-65", ".432", "lat_or_lon"),
        ("token eyJhbGciOiJIUzI1.eyJpc3MiOiJhYmNk", ".c2lnbmF0dXJlX3g", "jwt"),
        ("token eyJhbGciOiJIUzI1.eyJpc3MiOiJhYmNk\n", ".c2lnbmF0dXJlX3g", "jwt"),
        ("token eyJhbGciOiJIUzI1.eyJpc3Mi\n  OiJhYmNk.c2lnbm", "F0dXJlX3g", "jwt"),
        ("token gh", "p_abcdefghij0123456789ABCD", "github_token"),
        ("token gh", "o_abcdefghij0123456789ABCD", "github_token"),
        ("token github", "_pat_11ABCDEFG0123456789_abcdef", "github_token"),
        ("-----BEGIN OPENSSH PRIVATE", " KEY-----", "private_key"),
        ("-----BEGIN RSA PRIVATE", " KEY-----", "private_key"),
        ("api_key", "=s3cr3tvalue", "secret"),
        ('password: "', 'hunter22"', "secret"),
        ("f(password", "=hunter22, x=1)", "secret"),
        ("token: 'abcd", "1234'", "secret"),
        ("access_token", "=abc12345", "secret"),
        ("client_secret", "=s3cr3t99", "secret"),
        ('secret: "', 'xyz12345"', "secret"),
        ("in /Users", "/someone/x", "local_path"),
        ("disk /Volumes", "/data", "local_path"),
        ("in /home", "/someone/x", "local_path"),
        ("see ~", "/notes.txt", "local_path"),
        ("ha at homeassistant", ".local", "hostname"),
        ("ha at server", ".lan", "hostname"),
        ("ha at server", ".home", "hostname"),
        ("ha at ha", ".internal", "hostname"),
        ("ha at abcdef.ui.nabu", ".casa", "hostname"),
        ("ha at myha", ".duckdns.org", "hostname"),
        ("ha at ha.tail1234", ".ts.net", "hostname"),
        ("ha at homeassistant", ".fritz", "hostname"),
        ("ha at ha:", "8123/lovelace", "hostname"),
        ("use device_tracker", ".my_real_car", "ha_id"),
        ("use notify.mobile_app", "_pixel_9", "ha_id"),
        ("use person", ".someone", "ha_id"),
        ("use sensor", ".my_real_car_soc", "ha_id"),
        ("use binary_sensor", ".my_real_car_plug", "ha_id"),
        ("use zone", ".my_street", "ha_id"),
    ],
)
def test_pattern_catches(head: str, tail: str, name: str) -> None:
    """Each pattern finds its kind of data."""
    assert name in {n for n, _, _ in find(head + tail)}


@pytest.mark.parametrize(
    "text",
    [
        "commit 47e73d9a1b2c3d4e5f60718293a4b5c6d7e8f901",
        "version 2026.11.1 and 1.2.3.4.5",
        "Co-Authored-By: Claude <noreply@anthropic.com>",
        "send to notify.mobile_app_<device> or notify.mobile_app_*",
        "tracker device_tracker.car, power sensor.car_power, zone.office, zone.home",
        "price 0.1600, 0.45 per kWh",
        "date 2025-01-16 at 10:30:00, slice s[1::2], std::vector",
        "files sensor.py and binary_sensor.py; zone.entity_id",
        "from homeassistant.core import HomeAssistant; homeassistant.components.sensor",
        "docs at contributors.home-assistant.io and homeassistant.io",
        "password: str, api_key=${API_KEY}, password: <your password>, api_key: '***'",
        "lat=1.0, SHA256, UTF8, ULID 01JDXK7Q3ZB8W5",
        "f(token=token, secret=self.secret, password=password, client_secret=entry.data[k])",
        "token: str, secret: SecretStr, translation_key: 'meter_review'",
        "images icon@2x.png, dark_icon@3x.webp and (logo@2x.svg)",
    ],
)
def test_pattern_ignores(text: str) -> None:
    """Placeholders, code, SHAs, versions, times and dates are not hits."""
    assert find(text) == []


@pytest.mark.parametrize("word", ["a", "a.", "a-", "1", "A", "a@", "1.", "-"])
def test_long_word_scans_fast(word: str) -> None:
    """No backtracking blow-up (ReDoS): a 20000-char word scans in under 0.1 s."""
    text = word * (20000 // len(word))
    start = time.perf_counter()
    find(text)
    assert time.perf_counter() - start < 0.1


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout


def test_commit_messages_range_and_fallback() -> None:
    """The range is base..head; an unknown or zero base scans the full history of head.

    An explicit non-merge pair: on a merge HEAD, HEAD~1..HEAD also holds the merged commits.
    """
    if _git("rev-parse", "--is-shallow-repository").strip() == "true":
        pytest.skip("shallow clone: the history is incomplete")
    head = _git("rev-list", "--no-merges", "-1", "HEAD").strip()
    parents = _git("rev-list", "--parents", "-1", head).split()[1:]
    parent = parents[0] if parents else "0" * 40  # a root commit has no parent
    assert commit_messages(parent, head) == _git("log", "--format=%B", "-1", head)
    full = _git("log", "--format=%B", head)
    assert commit_messages("0" * 40, head) == full
    assert commit_messages("", head) == full
    assert commit_messages("f" * 40, head) == full  # old head gone (force-push)
    merge = _git("rev-list", "--merges", "-1", "HEAD").strip()
    if merge:  # a push of a merge to main scans the merge and every merged commit
        first = _git("rev-parse", f"{merge}^1").strip()
        merged = _git("log", "--format=%B", "-1", f"{merge}^2")
        assert merged in commit_messages(first, merge)
    with pytest.raises(subprocess.CalledProcessError):
        commit_messages(parent, "f" * 40)  # an unknown head is an error, not an empty scan


def test_tracked_files_are_clean() -> None:
    """No hits in any git-tracked text file, this one and the pattern module included."""
    files = {p.name for p in tracked()}
    assert {"test_privacy.py", "privacy_scan.py"} <= files  # no self-skip
    # Place and pattern name only: the matched text never goes into the output.
    assert [(path, name, line) for path, name, _, line in scan_files()] == []
