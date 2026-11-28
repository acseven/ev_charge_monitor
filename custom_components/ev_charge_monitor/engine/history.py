"""Replay of recorder history through the engine (plan 02, section 4). Pure Python, no HA.

The HA layer turns recorder states into ``Row`` objects keyed by role (``power``, ``status``,
``plug``, ``soc``) and gives one ``Period`` per car-integration source. Entity ids never reach
the engine.
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise

from .detector import DetectorConfig, EventKind, Phase, Sample, SessionDetector, replay
from .integrator import to_kw
from .models import EnergySegment, Session, SessionFlag, energy_kwh, to_utc

ROLES = ("power", "status", "plug", "soc")
TICK = timedelta(seconds=60)  # same as the live runtime
_HOUR = timedelta(hours=1)
_CUT = "__period_cut__"  # synthetic unplug value; never a real plug state


@dataclass(frozen=True, slots=True)
class Row:
    """One recorder state of one role."""

    ts: datetime
    state: str
    unit: str | None = None


@dataclass(slots=True)
class Period:
    """``[start, end)`` of one car-integration source: its rows, vocabulary and restart stops."""

    start: datetime
    end: datetime
    rows: dict[str, list[Row]]
    config: DetectorConfig = field(default_factory=DetectorConfig)
    stops: list[datetime] = field(default_factory=list)


def _unit_ok(row: Row) -> bool:
    try:
        to_kw("0", row.unit or "W")
    except ValueError:
        return False
    return True


def unsupported_rows(rows: dict[str, list[Row]]) -> list[Row]:
    """Power rows with a unit the engine cannot convert; the replay skips them (dry run count)."""
    return [row for row in rows.get("power", []) if not _unit_ok(row)]


def samples_from_rows(
    rows: dict[str, list[Row]], stops: Iterable[datetime] = ()
) -> Iterator[Sample]:
    """One partial sample per row, in time order; each restart stop = all roles unavailable."""
    items: list[tuple[datetime, Sample]] = []
    for role, role_rows in rows.items():
        if role not in ROLES:
            raise ValueError(f"unknown role: {role}")
        for row in role_rows:
            if role == "power" and not _unit_ok(row):
                continue
            unit = {"power_unit": row.unit} if role == "power" and row.unit else {}
            sample = Sample(ts=row.ts, **{role: row.state}, **unit)
            items.append((to_utc(row.ts), sample))
    present = [r for r in ROLES if r in rows]
    for ts in stops:
        items.append((to_utc(ts), Sample(ts=ts, **dict.fromkeys(present, "unavailable"))))
    items.sort(key=lambda item: item[0])  # stable: same-ts rows keep their order
    return (sample for _, sample in items)


def _window(period: Period, until: datetime) -> Iterator[Sample]:
    lo, hi = to_utc(period.start), min(to_utc(period.end), to_utc(until))
    for sample in samples_from_rows(period.rows, period.stops):
        if lo <= to_utc(sample.ts) < hi:
            yield sample


def import_periods(periods: list[Period], until: datetime) -> list[Session]:
    """Sessions that ENDED before ``until`` (flag ``imported``); open and DISCARDED ones are not.

    A session open at a period end continues in the next period when the two touch (the detector
    switches vocabulary); else it ends at the period end, with the flag ``gaps`` when it was still
    charging or stopping there. Power rows with an unsupported unit are skipped (see
    ``unsupported_rows``). Raises ``ValueError`` when periods overlap.
    """
    periods = sorted(periods, key=lambda p: to_utc(p.start))
    for prev, nxt in pairwise(periods):
        if to_utc(nxt.start) < to_utc(prev.end):
            raise ValueError("periods overlap")
    sessions: list[Session] = []
    detector: SessionDetector | None = None
    for i, period in enumerate(periods):
        if detector is None:
            detector = SessionDetector(period.config)
        detector.config = period.config
        stop = min(to_utc(period.end), to_utc(until))
        events = replay(detector, _window(period, until), tick_every=TICK, until=stop)
        nxt = periods[i + 1] if i + 1 < len(periods) else None
        touches = nxt is not None and to_utc(nxt.start) == to_utc(period.end)
        cut, lost = None, False
        if not touches and to_utc(period.end) < to_utc(until):
            # End the open session with a synthetic unplug at the period end. A session that was
            # charging or stopping there lost data (gaps); a paused one had stopped normally.
            lost = detector.phase in (Phase.CHARGING, Phase.STOPPING)
            detector.config = replace(period.config, plug_disconnected_values=frozenset({_CUT}))
            cut = detector.update(Sample(ts=stop, power=0, plug=_CUT))
            detector = None
        for event in events:
            if event.kind is EventKind.ENDED:
                sessions.append(event.session)
        for event in cut or []:
            if event.kind is EventKind.ENDED:
                if lost:
                    event.session.flags.add(SessionFlag.GAPS)
                sessions.append(event.session)
    for session in sessions:
        session.flags.add(SessionFlag.IMPORTED)
    return sessions


def _hour(ts: datetime) -> datetime:
    return to_utc(ts).replace(minute=0, second=0, microsecond=0)


def split_hours(segments: list[EnergySegment]) -> dict[datetime, Decimal]:
    """kWh per UTC hour (the statistics rows of plan 02, section 6.1), in time order."""
    hours: dict[datetime, Decimal] = {}
    for seg in segments:
        t, end = to_utc(seg.start), to_utc(seg.end)
        while t < end:
            h = _hour(t)
            edge = min(h + _HOUR, end)
            hours[h] = hours.get(h, Decimal(0)) + energy_kwh(seg.power_kw, t, edge)
            t = edge
    return dict(sorted(hours.items()))


def spread_hours(start: datetime, end: datetime, kwh: Decimal) -> dict[datetime, Decimal]:
    """``kwh`` spread evenly over ``[start, end]`` (manual sessions, old live sessions)."""
    span = (to_utc(end) - to_utc(start)) / timedelta(microseconds=1)
    if span <= 0:
        return {_hour(start): kwh}
    power = kwh / (Decimal(int(span)) / Decimal(3_600_000_000))
    return split_hours([EnergySegment(start, end, power)])
