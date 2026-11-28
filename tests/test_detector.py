"""Tests for the session detector."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from engine.detector import (
    DetectorConfig,
    EventKind,
    Phase,
    Sample,
    SessionDetector,
    replay,
)
from engine.models import EnergySource, SessionFlag

from .conftest import at, close


def kinds(events: list) -> list[EventKind]:
    return [e.kind for e in events]


def plug_in_and_charge(det: SessionDetector, start: float = 0, power: int = 7000) -> list:
    return [
        *det.update(Sample(at(start), plug="Connected", soc=40)),
        *det.update(Sample(at(start), status="Charging", power=power)),
    ]


def test_start_needs_confirmation() -> None:
    det = SessionDetector()
    assert plug_in_and_charge(det) == []
    assert det.phase is Phase.PENDING
    assert det.tick(at(0.5)) == []
    events = det.tick(at(1))
    assert kinds(events) == [EventKind.STARTED]
    assert events[0].ts == at(1)
    assert events[0].session.start == at(0)
    assert det.phase is Phase.CHARGING


def test_blip_shorter_than_confirm_is_ignored() -> None:
    det = SessionDetector()
    det.update(Sample(at(0), power=3000))
    det.update(Sample(at(0.5), power=0))
    assert det.phase is Phase.IDLE
    assert det.tick(at(5)) == []


def test_power_alone_starts_session() -> None:
    det = SessionDetector()
    det.update(Sample(at(0), power=250))
    assert kinds(det.tick(at(1))) == [EventKind.STARTED]


def test_power_below_threshold_does_not_start() -> None:
    det = SessionDetector()
    det.update(Sample(at(0), power=150))
    assert det.tick(at(10)) == []
    assert det.phase is Phase.IDLE


def test_status_alone_starts_session_case_insensitive() -> None:
    det = SessionDetector(DetectorConfig.create(charging_values=["Charging", "ChargingDC"]))
    det.update(Sample(at(0), status="CHARGINGDC"))
    assert kinds(det.tick(at(1))) == [EventKind.STARTED]


def test_full_session_end_and_events() -> None:
    det = SessionDetector()
    plug_in_and_charge(det)
    det.tick(at(1))
    det.update(Sample(at(30), soc=50))
    events = det.update(Sample(at(60), status="Idle", power=0, soc=55))
    assert events == []
    assert det.phase is Phase.STOPPING
    assert det.stopped_at == at(60)
    assert kinds(det.tick(at(63))) == [EventKind.STOPPED]
    assert det.phase is Phase.PAUSED
    events = det.tick(at(75))
    assert kinds(events) == [EventKind.ENDED]
    s = events[0].session
    assert events[0].ts == at(75)  # stop + 15 min merge gap
    assert s.start == at(0)
    assert s.end == at(60)
    assert s.energy_kwh == Decimal(7)
    assert s.soc_start == 40
    assert s.soc_end == 55
    assert s.energy_source is EnergySource.POWER
    assert s.duration_min == 60
    assert det.phase is Phase.IDLE


def test_unplug_ends_immediately() -> None:
    det = SessionDetector()
    plug_in_and_charge(det)
    det.tick(at(1))
    det.update(Sample(at(30), status="Idle", power=0))
    events = det.update(Sample(at(31), plug="Disconnected"))
    assert kinds(events) == [EventKind.ENDED]
    assert events[0].session.end == at(30)


def test_unplug_while_charging_ends_at_unplug() -> None:
    det = SessionDetector()
    plug_in_and_charge(det)
    det.tick(at(1))
    events = det.update(Sample(at(30), plug="Disconnected"))  # power still reported (stale)
    assert kinds(events) == [EventKind.ENDED]
    assert events[0].session.end == at(30)
    assert events[0].session.energy_kwh == Decimal("3.5")


def test_end_requires_both_status_and_power() -> None:
    det = SessionDetector()
    plug_in_and_charge(det)
    det.tick(at(1))
    det.update(Sample(at(10), status="Idle"))  # power still 7 kW
    assert det.phase is Phase.CHARGING
    det.update(Sample(at(11), power=0))
    assert det.phase is Phase.STOPPING


def test_flapping_status_does_not_split_session() -> None:
    det = SessionDetector()
    det.update(Sample(at(0), plug="Connected", status="Charging"))
    det.tick(at(1))
    events = []
    for i in range(2, 40, 2):
        events += det.update(Sample(at(i), status="Idle"))
        events += det.update(Sample(at(i + 1), status="Charging"))
    assert events == []
    assert det.phase is Phase.CHARGING


def test_flap_longer_than_debounce_merges_within_gap() -> None:
    det = SessionDetector()
    events = plug_in_and_charge(det)
    events += det.tick(at(1))
    events += det.update(Sample(at(30), status="Idle", power=0))
    events += det.tick(at(35))  # STOPPED (> 3 min)
    events += det.update(Sample(at(40), status="Charging", power=7000))  # 10 min later
    events += det.tick(at(41))  # resume confirmed
    events += det.update(Sample(at(70), status="Idle", power=0))
    events += det.update(Sample(at(71), plug="Disconnected"))
    assert kinds(events) == [
        EventKind.STARTED,
        EventKind.STOPPED,
        EventKind.RESUMED,
        EventKind.ENDED,
    ]
    s = events[-1].session
    assert SessionFlag.MERGED in s.flags
    assert s.start == at(0)
    assert s.end == at(70)
    assert s.energy_kwh == Decimal(7)  # 30 min + 30 min at 7 kW, pause not counted


def test_restart_after_merge_gap_is_new_session() -> None:
    det = SessionDetector()
    events = plug_in_and_charge(det)
    events += det.tick(at(1))
    events += det.update(Sample(at(30), status="Idle", power=0))
    events += det.update(Sample(at(50), status="Charging", power=7000))  # 20 min later
    events += det.tick(at(51))
    assert kinds(events) == [
        EventKind.STARTED,
        EventKind.STOPPED,
        EventKind.ENDED,
        EventKind.STARTED,
    ]
    assert events[2].ts == at(45)
    assert events[3].session.start == at(50)
    assert events[3].session.session_id != events[2].session.session_id


def test_no_merge_after_unplug() -> None:
    det = SessionDetector()
    events = plug_in_and_charge(det)
    events += det.tick(at(1))
    events += det.update(Sample(at(30), status="Idle", power=0))
    events += det.tick(at(34))
    events += det.update(Sample(at(36), plug="Disconnected"))
    events += det.update(Sample(at(38), plug="Connected", status="Charging", power=7000))
    events += det.tick(at(39))
    assert kinds(events) == [
        EventKind.STARTED,
        EventKind.STOPPED,
        EventKind.ENDED,
        EventKind.STARTED,
    ]


def test_unavailable_never_ends_session() -> None:
    det = SessionDetector()
    plug_in_and_charge(det)
    det.tick(at(1))
    events = det.update(
        Sample(at(10), status="unavailable", power="unavailable", plug="unknown", soc="unknown")
    )
    for m in range(11, 120):
        events += det.tick(at(m))
    assert events == []
    assert det.phase is Phase.CHARGING
    events = det.update(Sample(at(120), status="Charging", power=7000))
    events += det.update(Sample(at(130), status="Idle", power=0))
    events += det.update(Sample(at(131), plug="Disconnected"))
    assert kinds(events) == [EventKind.ENDED]
    s = events[0].session
    assert s.gaps_min == Decimal(110)
    assert SessionFlag.GAPS in s.flags
    # 10 min + 10 min at 7 kW; the 110-min hole is not integrated
    assert close(s.energy_kwh, Decimal(7) * 20 / 60)


def test_short_unavailable_during_charge_is_bridged() -> None:
    det = SessionDetector()
    plug_in_and_charge(det, power=6000)
    det.tick(at(1))
    det.update(Sample(at(20), power="unavailable"))
    det.update(Sample(at(25), power=6000))
    det.update(Sample(at(60), status="Idle", power=0))
    events = det.update(Sample(at(61), plug="Disconnected"))
    assert events[0].session.energy_kwh == Decimal(6)
    assert events[0].session.gaps_min == 0


def test_small_session_discarded() -> None:
    det = SessionDetector()
    plug_in_and_charge(det, power=1000)
    det.tick(at(1))
    events = det.update(Sample(at(5), status="Idle", power=0, plug="Disconnected"))
    assert kinds(events) == [EventKind.DISCARDED]
    assert events[0].session.energy_kwh < Decimal("0.2")


def test_soc_only_fallback_when_no_power() -> None:
    det = SessionDetector()
    det.update(Sample(at(0), plug="Connected", status="Charging", soc=40))
    det.tick(at(1))
    det.update(Sample(at(60), soc=50))
    events = det.update(Sample(at(61), status="Idle", plug="Disconnected"))
    s = events[0].session
    assert events[0].kind is EventKind.ENDED
    assert s.energy_source is EnergySource.SOC
    assert s.energy_kwh == Decimal("7.9")  # 10 % of 79 kWh
    assert SessionFlag.NO_POWER in s.flags


def test_soc_end_uses_max_after_stop_for_lagging_soc() -> None:
    det = SessionDetector()
    plug_in_and_charge(det)
    det.tick(at(1))
    det.update(Sample(at(60), status="Idle", power=0, soc=70))
    det.update(Sample(at(62), soc=72))  # late report
    det.update(Sample(at(70), soc=71))  # rounding wobble
    events = det.update(Sample(at(71), plug="Disconnected"))
    assert events[0].session.soc_end == 72


def test_soc_validation_figures() -> None:
    det = SessionDetector()
    plug_in_and_charge(det, power=7900)
    det.tick(at(1))
    det.update(Sample(at(60), status="Idle", power=0, soc=50))
    events = det.update(Sample(at(61), plug="Disconnected"))
    s = events[0].session
    assert s.soc_energy_kwh == Decimal("7.9")
    assert s.soc_diff_pct == 0


def test_restart_mid_session_serialize_deserialize() -> None:
    det = SessionDetector()
    plug_in_and_charge(det, power=6000)
    det.tick(at(1))
    det.tick(at(30))
    state = json.loads(json.dumps(det.to_dict()))  # must be JSON-safe
    # HA restarts; 2 minutes later the car reports again
    restored = SessionDetector.from_dict(state)
    assert restored.phase is Phase.CHARGING
    events = restored.update(Sample(at(32), status="Charging", power=6000))
    events += restored.update(Sample(at(60), status="Idle", power=0))
    events += restored.update(Sample(at(61), plug="Disconnected"))
    assert kinds(events) == [EventKind.ENDED]
    s = events[0].session
    assert s.start == at(0)
    assert s.energy_kwh == Decimal(6)  # 2-min downtime bridged
    assert SessionFlag.RESTORED in s.flags


def test_long_restart_downtime_is_a_gap() -> None:
    det = SessionDetector()
    plug_in_and_charge(det, power=6000)
    det.tick(at(1))
    det.tick(at(30))
    restored = SessionDetector.from_dict(det.to_dict())
    events = restored.update(Sample(at(60), status="Charging", power=6000))
    events += restored.update(Sample(at(90), status="Idle", power=0))
    events += restored.update(Sample(at(91), plug="Disconnected"))
    s = events[0].session
    assert s.gaps_min == Decimal(30)
    assert s.energy_kwh == Decimal(6)


def test_restart_while_paused_still_merges() -> None:
    det = SessionDetector()
    plug_in_and_charge(det)
    det.tick(at(1))
    det.update(Sample(at(30), status="Idle", power=0))
    det.tick(at(34))
    assert det.phase is Phase.PAUSED
    restored = SessionDetector.from_dict(det.to_dict())
    events = restored.update(Sample(at(40), status="Charging", power=7000))
    events += restored.tick(at(41))
    assert kinds(events) == [EventKind.RESUMED]


def test_out_of_order_sample_ignored() -> None:
    det = SessionDetector()
    det.update(Sample(at(10), power=0))
    assert det.update(Sample(at(5), power=5000)) == []
    assert det.phase is Phase.IDLE


def test_current_session_snapshot() -> None:
    det = SessionDetector()
    assert det.current_session() is None
    plug_in_and_charge(det, power=6000)
    det.tick(at(1))
    det.tick(at(10))
    snap = det.current_session()
    assert snap is not None
    assert snap.end is None
    assert snap.energy_kwh == Decimal(1)


def test_replay_helper_with_until() -> None:
    det = SessionDetector()
    samples = [
        Sample(at(0), plug="Connected", status="Charging", power=7000),
        Sample(at(30), status="Idle", power=0),
    ]
    events = replay(det, samples, tick_every=timedelta(seconds=60), until=at(60))
    assert kinds(events) == [EventKind.STARTED, EventKind.STOPPED, EventKind.ENDED]


def test_dst_change_day_with_local_timestamps() -> None:
    lis = ZoneInfo("Europe/Lisbon")
    start = datetime(2026, 10, 25, 0, 30, tzinfo=lis)  # WEST (UTC+1)
    end = datetime(2026, 10, 25, 3, 0, tzinfo=lis)  # WET (UTC+0): 3.5 real hours later
    det = SessionDetector()
    events = det.update(Sample(start, plug="Connected", status="Charging", power=2000, soc=20))
    for minute in range(1, 210):  # real minutes: add in UTC (local + timedelta is wall clock)
        events += det.tick(start.astimezone(UTC) + timedelta(minutes=minute))
    events += det.update(Sample(end, status="Idle", power=0, plug="Disconnected", soc=29))
    assert kinds(events) == [EventKind.STARTED, EventKind.ENDED]
    s = events[-1].session
    assert close(s.energy_kwh, Decimal(7))
    assert s.duration == timedelta(hours=3, minutes=30)
    assert s.duration_min == 210


# ---------------------------------------------------------------- slow polling (Q6, 300 s)
POLL = timedelta(seconds=300)
SLOW = {"start_confirm": timedelta(minutes=6), "end_after": timedelta(minutes=6)}


def _polled(watts: list[int]) -> list[Sample]:
    t0 = datetime(2026, 11, 2, 8, 0, tzinfo=UTC)
    return [Sample(ts=t0 + i * POLL, power=w) for i, w in enumerate(watts)]


def _kinds(config: DetectorConfig, watts: list[int]) -> list[EventKind]:
    samples = _polled(watts)
    until = samples[-1].ts + timedelta(hours=1)
    return [e.kind for e in replay(SessionDetector(config), samples, until=until)]


def test_start_confirm_default_unchanged() -> None:
    assert DetectorConfig().start_confirm == timedelta(seconds=60)


def test_slow_poll_single_sample_blip() -> None:
    blip = [0, 7000, 0]
    assert EventKind.ENDED in _kinds(DetectorConfig(), blip)  # 60 s confirm: 0.58 kWh session
    assert _kinds(DetectorConfig(**SLOW), blip) == []


def test_slow_poll_single_zero_in_pause() -> None:
    watts = [7000] * 5 + [0] + [7000] * 5 + [0]
    assert _kinds(DetectorConfig(), watts).count(EventKind.STOPPED) == 2
    kinds = _kinds(DetectorConfig(**SLOW), watts)
    assert kinds == [EventKind.STARTED, EventKind.STOPPED, EventKind.ENDED]
