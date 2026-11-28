"""Tests for the history replay (plan 02, slice 1): rows -> sessions, hour split, source."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal as D
from zoneinfo import ZoneInfo

import pytest
from engine.detector import DetectorConfig
from engine.history import (
    Period,
    Row,
    import_periods,
    samples_from_rows,
    split_hours,
    spread_hours,
    unsupported_rows,
)
from engine.models import EnergySegment, Session, SessionFlag, session_source

from .conftest import close

T0 = datetime(2026, 10, 5, 8, 2, tzinfo=UTC)
POLL = timedelta(seconds=300)
SLOW = DetectorConfig(start_confirm=timedelta(minutes=6), end_after=timedelta(minutes=6))
# Old car integration: other status words (generic, invented for the test).
OLD = DetectorConfig.create(
    charging_values=("In progress",),
    start_confirm=timedelta(minutes=6),
    end_after=timedelta(minutes=6),
)


def polled(watts: Sequence[float], start: datetime = T0, unit: str = "W") -> list[Row]:
    return [Row(start + i * POLL, str(w), unit) for i, w in enumerate(watts)]


def period(power: list[Row], *, start=T0, hours=24, config=SLOW, **kw) -> Period:
    return Period(start, start + timedelta(hours=hours), {"power": power}, config, **kw)


def one(sessions: list[Session]) -> Session:
    assert len(sessions) == 1, sessions
    return sessions[0]


def test_slow_cadence_one_session() -> None:
    """12 rows of 7 kW every 300 s = 1 h, then 0: one session of 7 kWh."""
    p = period(polled([7000] * 12 + [0]))
    s = one(import_periods([p], until=p.end))
    assert s.start == T0
    assert close(s.energy_kwh, D(7))
    assert SessionFlag.IMPORTED in s.flags


def test_blip_and_single_zero() -> None:
    """One-row blip: no session. One zero row in a charge: one session, not two."""
    assert import_periods([period(polled([0, 7000, 0, 0]))], until=T0 + timedelta(days=1)) == []
    watts = [7000] * 6 + [0] + [7000] * 6 + [0]
    s = one(import_periods([period(polled(watts))], until=T0 + timedelta(days=1)))
    assert SessionFlag.MERGED not in s.flags


def test_kw_and_w_same_energy() -> None:
    w = import_periods([period(polled([7000] * 12 + [0]))], until=T0 + timedelta(days=1))
    kw = import_periods([period(polled([7] * 12 + [0], unit="kW"))], until=T0 + timedelta(days=1))
    assert one(w).energy_kwh == one(kw).energy_kwh


def test_restart_is_a_gap_not_energy() -> None:
    """HA down for 1 h in a charge: the held power is not integrated over the downtime."""
    rows = polled([7000] * 6)  # 30 min
    back = T0 + timedelta(minutes=90)
    rows += polled([7000] * 6 + [0], start=back)
    s = one(
        import_periods([period(rows, stops=[T0 + timedelta(minutes=30)])], until=T0 + timedelta(1))
    )
    assert SessionFlag.GAPS in s.flags
    assert s.energy_kwh < D(8)  # about 2 x 30 min of 7 kW, never the 1 h of downtime


def test_two_periods_touching_with_old_vocabulary() -> None:
    """A charge that crosses the switch of the car integration stays one session."""
    switch = T0 + timedelta(minutes=30)
    old = Period(
        T0,
        switch,
        {"power": polled([7000] * 6), "status": [Row(T0, "In progress")]},
        OLD,
    )
    new = Period(
        switch,
        switch + timedelta(hours=6),
        {
            "power": polled([7000] * 6 + [0], start=switch),
            "status": [Row(switch, "Charging"), Row(switch + 6 * POLL, "Complete")],
        },
        SLOW,
    )
    s = one(import_periods([old, new], until=new.end))
    assert close(s.energy_kwh, D(7))
    assert SessionFlag.GAPS not in s.flags


def test_period_end_not_touching_ends_session_with_gap() -> None:
    p = period(polled([7000] * 6), hours=1)  # rows stop while charging, period ends at 1 h
    later = period(polled([0], start=T0 + timedelta(days=2)), start=T0 + timedelta(days=2))
    s = one(import_periods([p, later], until=later.end))
    assert SessionFlag.GAPS in s.flags
    assert s.end is not None
    assert s.end <= p.end


def test_session_open_at_until_is_not_returned() -> None:
    p = period(polled([7000] * 12))
    assert import_periods([p], until=T0 + timedelta(hours=2)) == []


def test_split_hours() -> None:
    """Segments split at UTC hour boundaries; the hours add up to the energy."""
    segs = [EnergySegment(T0, T0 + timedelta(minutes=88), D(6))]  # 08:02 .. 09:30
    hours = split_hours(segs)
    h8 = datetime(2026, 10, 5, 8, tzinfo=UTC)
    assert list(hours) == [h8, h8 + timedelta(hours=1)]
    assert close(hours[h8], D("5.8"))
    assert close(sum(hours.values(), D(0)), D("8.8"))


def test_spread_hours() -> None:
    start = datetime(2026, 10, 5, 8, 30, tzinfo=UTC)
    hours = spread_hours(start, start + timedelta(hours=1), D(10))
    assert [close(v, D(5)) for v in hours.values()] == [True, True]
    assert spread_hours(start, start, D(1)) == {datetime(2026, 10, 5, 8, tzinfo=UTC): D(1)}


def test_session_source() -> None:
    s = Session(start=T0)
    assert session_source(s) == "live"
    s.flags.add(SessionFlag.IMPORTED)
    assert session_source(s) == "imported"
    s.flags.add(SessionFlag.MANUAL)
    assert session_source(s) == "manual"
    assert SessionFlag.PRICE_TODAY == "price_today"


# --------------------------------------------------------------------- review nits (PR #7)
DAY = T0 + timedelta(days=1)


def test_paused_at_cut_has_no_gaps() -> None:
    """Normal stop (0 W at 60 min), period cut at 66 min: the session ends without gaps."""
    p = period(polled([7000] * 12 + [0]), hours=0)
    p.end = T0 + timedelta(minutes=66)
    later = period(polled([0], start=T0 + timedelta(days=2)), start=T0 + timedelta(days=2))
    s = one(import_periods([p, later], until=later.end))
    assert SessionFlag.GAPS not in s.flags
    assert s.end == T0 + timedelta(minutes=60)


def test_cut_without_plug_vocabulary() -> None:
    cfg = DetectorConfig.create(plug_disconnected_values=(), start_confirm=timedelta(minutes=6))
    p = period(polled([7000] * 6), hours=1, config=cfg)
    later = period(polled([0], start=T0 + timedelta(days=2)), start=T0 + timedelta(days=2))
    s = one(import_periods([p, later], until=later.end))
    assert SessionFlag.GAPS in s.flags


def test_unsupported_unit_row_skipped_and_counted() -> None:
    rows = polled([7000] * 12 + [0])
    bad = Row(T0 + timedelta(minutes=2), "5", "VA")
    assert unsupported_rows({"power": [*rows, bad]}) == [bad]
    s = one(import_periods([period([*rows, bad])], until=DAY))
    assert close(s.energy_kwh, D(7))


def test_overlapping_periods_refused() -> None:
    a = period(polled([0]), hours=2)
    b = period(polled([0]), start=T0 + timedelta(hours=1))
    with pytest.raises(ValueError, match="overlap"):
        import_periods([b, a], until=b.end)


def test_empty_inputs() -> None:
    assert import_periods([], until=DAY) == []
    assert import_periods([period([])], until=DAY) == []


def test_non_utc_unsorted_duplicate_rows() -> None:
    """Rows in another offset, shuffled and doubled, give the same session."""
    plus2 = timezone(timedelta(hours=2))
    rows = [Row(r.ts.astimezone(plus2), r.state, r.unit) for r in polled([7000] * 12 + [0])]
    mixed = list(reversed(rows)) + rows[3:6]
    s = one(import_periods([period(mixed)], until=DAY))
    assert s.start == T0
    assert close(s.energy_kwh, D(7))


def test_naive_datetime_raises() -> None:
    naive = Row(datetime(2026, 10, 5, 8, 0), "7000", "W")
    with pytest.raises(ValueError, match="naive"):
        list(samples_from_rows({"power": [naive]}))


def test_unavailable_and_unknown_rows() -> None:
    """Power unavailable for 30 min in a charge = gap; unknown status is ignored."""
    rows = [*polled([7000] * 6), Row(T0 + 6 * POLL, "unavailable")]
    rows += polled([7000] * 6 + [0], start=T0 + timedelta(minutes=60))
    status = [Row(T0, "unknown")]
    p = Period(T0, DAY, {"power": rows, "status": status}, SLOW)
    s = one(import_periods([p], until=DAY))
    assert SessionFlag.GAPS in s.flags
    assert close(s.energy_kwh, D(7))


def test_replay_hours_sum_to_session_energy() -> None:
    s = one(import_periods([period(polled([7000, 3500, 11000] * 9 + [0]))], until=DAY))
    hours = split_hours(s.segments)
    assert len(hours) == 3
    assert close(sum(hours.values(), D(0)), s.energy_kwh)


LISBON = ZoneInfo("Europe/Lisbon")


def test_hours_dst_fall_back() -> None:
    """25 Oct 2026: 02:00 local -> 01:00. 00:30 to 01:30 local (second) is 2 h in UTC."""
    start = datetime(2026, 10, 25, 0, 30, tzinfo=LISBON)
    end = datetime(2026, 10, 25, 1, 30, fold=1, tzinfo=LISBON)
    hours = split_hours([EnergySegment(start, end, D(1))])
    assert list(hours.values()) == [D("0.5"), D(1), D("0.5")]
    assert close(sum(spread_hours(start, end, D(4)).values(), D(0)), D(4))
    assert len(spread_hours(start, end, D(4))) == 3


def test_hours_dst_spring_forward() -> None:
    """29 Mar 2026: 01:00 local -> 02:00. 00:30 to 02:30 local is 1 h in UTC."""
    start = datetime(2026, 3, 29, 0, 30, tzinfo=LISBON)
    end = datetime(2026, 3, 29, 2, 30, tzinfo=LISBON)
    hours = split_hours([EnergySegment(start, end, D(2))])
    assert list(hours) == [
        datetime(2026, 3, 29, 0, tzinfo=UTC),
        datetime(2026, 3, 29, 1, tzinfo=UTC),
    ]
    assert close(sum(hours.values(), D(0)), D(2))
    assert close(sum(spread_hours(start, end, D(3)).values(), D(0)), D(3))


def test_spread_hours_end_not_after_start() -> None:
    start = datetime(2026, 10, 5, 8, 30, tzinfo=UTC)
    h8 = datetime(2026, 10, 5, 8, tzinfo=UTC)
    assert spread_hours(start, start - timedelta(hours=1), D(2)) == {h8: D(2)}
