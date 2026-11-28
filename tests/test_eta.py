"""Tests for ETA and alert scheduling."""

from datetime import timedelta

import pytest
from engine.eta import (
    AlertConfig,
    AlertKind,
    AlertScheduler,
    ChargeSnapshot,
    EtaSource,
    alert_minutes,
    estimate_eta,
)

from .conftest import at


def test_eta_reached() -> None:
    r = estimate_eta(at(0), soc=80, target_soc=80)
    assert r is not None
    assert r.source is EtaSource.REACHED
    assert r.minutes == 0


def test_eta_from_power_and_capacity() -> None:
    r = estimate_eta(at(0), soc=50, target_soc=80, power_kw=7.4)
    assert r is not None
    assert r.source is EtaSource.POWER
    expected = 0.30 * 79 / (7.4 * 0.95) * 60
    assert r.minutes == pytest.approx(expected)
    assert r.eta == at(0) + timedelta(minutes=expected)


def test_eta_prefers_car_full_time() -> None:
    r = estimate_eta(at(0), soc=50, power_kw=7.4, car_full_at=at(120), car_minutes_to_full=999)
    assert r is not None
    assert r.source is EtaSource.CAR_FULL_AT
    assert r.minutes == pytest.approx(120)


def test_eta_car_time_to_full_and_scaled_target() -> None:
    r = estimate_eta(at(0), soc=50, car_minutes_to_full=100)
    assert r is not None
    assert r.source is EtaSource.CAR_TIME_TO_FULL
    assert r.minutes == 100
    scaled = estimate_eta(at(0), soc=50, target_soc=80, car_target_soc=100, car_minutes_to_full=100)
    assert scaled is not None
    assert scaled.minutes == pytest.approx(60)


def test_eta_target_above_car_limit_uses_power() -> None:
    r = estimate_eta(
        at(0), soc=50, target_soc=100, car_target_soc=80, car_minutes_to_full=60, power_kw=11
    )
    assert r is not None
    assert r.source is EtaSource.POWER


def test_eta_stale_car_time_ignored() -> None:
    r = estimate_eta(at(10), soc=50, car_full_at=at(5), power_kw=None)
    assert r is None


def test_eta_none_without_data() -> None:
    assert estimate_eta(at(0), soc=None, power_kw=7) is None
    assert estimate_eta(at(0), soc=50, power_kw=0) is None


def snap(minute: float, **kw: object) -> ChargeSnapshot:
    return ChargeSnapshot(now=at(minute), **kw)  # type: ignore[arg-type]


def test_minutes_before_fire_once_each() -> None:
    sched = AlertScheduler(AlertConfig(minutes_before=(30, 15, 5)))
    eta = at(60)
    assert sched.evaluate(snap(20, charging=True, eta=eta)) == []
    a = sched.evaluate(snap(31, charging=True, eta=eta))
    assert [(x.kind, x.minutes) for x in a] == [(AlertKind.MINUTES_BEFORE, 30)]
    assert sched.evaluate(snap(32, charging=True, eta=eta)) == []
    assert [x.minutes for x in sched.evaluate(snap(46, charging=True, eta=eta))] == [15]
    assert [x.minutes for x in sched.evaluate(snap(56, charging=True, eta=eta))] == [5]
    assert sched.evaluate(snap(58, charging=True, eta=eta)) == []


def test_minutes_before_jump_announces_tightest_only() -> None:
    sched = AlertScheduler(AlertConfig(minutes_before=(30, 15, 5)))
    a = sched.evaluate(snap(57, charging=True, eta=at(60)))
    assert [x.minutes for x in a] == [5]
    assert sched.evaluate(snap(58, charging=True, eta=at(60))) == []


def test_target_reached() -> None:
    sched = AlertScheduler(AlertConfig(minutes_before=(), target_soc=80))
    assert sched.evaluate(snap(0, charging=True, soc=79)) == []
    assert [x.kind for x in sched.evaluate(snap(1, charging=True, soc=80))] == [
        AlertKind.TARGET_REACHED
    ]
    assert sched.evaluate(snap(2, charging=True, soc=81)) == []


def test_stopped_early_only_with_plug_connected() -> None:
    cfg = AlertConfig(minutes_before=(), target_soc=80, cable_connected_after_min=None)
    sched = AlertScheduler(cfg)
    unplugged = snap(0, charging=False, soc=60, stopped_at=at(0), plug_connected=False)
    assert sched.evaluate(unplugged) == []
    plugged = snap(1, charging=False, soc=60, stopped_at=at(0), plug_connected=True)
    assert [x.kind for x in sched.evaluate(plugged)] == [AlertKind.STOPPED_EARLY]
    near_target = AlertScheduler(cfg)
    near = snap(1, charging=False, soc=79, stopped_at=at(0), plug_connected=True)
    assert near_target.evaluate(near) == []


def test_cable_still_connected_public_only() -> None:
    cfg = AlertConfig(minutes_before=(), stopped_early=False, cable_connected_after_min=15)
    sched = AlertScheduler(cfg)
    base = {"charging": False, "stopped_at": at(0), "plug_connected": True}
    assert sched.evaluate(snap(20, is_public=False, **base)) == []
    assert sched.evaluate(snap(14, is_public=True, **base)) == []
    a = sched.evaluate(snap(15, is_public=True, **base))
    assert [(x.kind, x.minutes) for x in a] == [(AlertKind.CABLE_STILL_CONNECTED, 15)]
    assert sched.evaluate(snap(30, is_public=True, **base)) == []
    anywhere = AlertScheduler(AlertConfig(minutes_before=(), cable_alert_public_only=False))
    assert anywhere.evaluate(snap(20, soc=100, **base))[0].kind is AlertKind.CABLE_STILL_CONNECTED


def test_next_check() -> None:
    sched = AlertScheduler(AlertConfig(minutes_before=(30, 10)))
    s = snap(0, charging=True, eta=at(60))
    assert sched.next_check(s) == at(30)
    sched.evaluate(snap(31, charging=True, eta=at(60)))
    assert sched.next_check(snap(31, charging=True, eta=at(60))) == at(50)
    stopped = snap(70, charging=False, stopped_at=at(65), plug_connected=True, is_public=True)
    assert sched.next_check(stopped) == at(80)
    assert sched.next_check(snap(0, charging=False)) is None


def test_scheduler_roundtrip_and_reset() -> None:
    sched = AlertScheduler(AlertConfig(minutes_before=(15,)))
    sched.evaluate(snap(50, charging=True, eta=at(60)))
    restored = AlertScheduler.from_dict(sched.to_dict(), sched.config)
    assert restored.evaluate(snap(51, charging=True, eta=at(60))) == []
    restored.reset()
    assert len(restored.evaluate(snap(51, charging=True, eta=at(60)))) == 1


def test_alert_minutes_normalise() -> None:
    assert alert_minutes([5, 30, 15, 5, 0, -1]) == (30, 15, 5)
