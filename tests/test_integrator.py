"""Tests for the energy integrator."""

from datetime import timedelta
from decimal import Decimal

import pytest
from engine.integrator import EnergyIntegrator, to_kw

from .conftest import at


def test_to_kw_units_and_unavailable() -> None:
    assert to_kw(2300, "W") == Decimal("2.3")
    assert to_kw("2.3", "kW") == Decimal("2.3")
    assert to_kw("0.0023", "MW") == Decimal("2.3")
    assert to_kw("unavailable") is None
    assert to_kw("unknown") is None
    assert to_kw(None) is None
    assert to_kw("garbage") is None
    assert to_kw(-500) == 0
    with pytest.raises(ValueError, match="unsupported"):
        to_kw(1, "hp")


def test_left_riemann_constant_power() -> None:
    integ = EnergyIntegrator()
    integ.add(at(0), 2000)
    integ.add(at(60), 0)  # 2 kW held for one hour (left method)
    assert integ.energy_kwh == Decimal(2)
    assert integ.gaps_min == 0


def test_left_method_uses_previous_value() -> None:
    integ = EnergyIntegrator()
    integ.add(at(0), 1000)
    integ.add(at(30), 3000)
    integ.add(at(60), 0)
    # 1 kW × 0.5 h + 3 kW × 0.5 h
    assert integ.energy_kwh == Decimal(2)


def test_long_interval_between_valid_samples_is_integrated() -> None:
    # HA records only changes: 50 minutes at constant power is normal, not a gap.
    integ = EnergyIntegrator()
    integ.add(at(0), 2400)
    integ.add(at(50), 2400)
    integ.add(at(60), 0)
    assert integ.energy_kwh == Decimal("2.4")
    assert integ.gaps_min == 0


def test_tick_makes_energy_visible_without_changing_result() -> None:
    ticked = EnergyIntegrator()
    ticked.add(at(0), 6000)
    for minute in range(1, 30):
        ticked.tick(at(minute))
        assert ticked.energy_kwh == Decimal(6) * minute / 60
    ticked.add(at(30), 0)
    plain = EnergyIntegrator()
    plain.add(at(0), 6000)
    plain.add(at(30), 0)
    assert ticked.energy_kwh == plain.energy_kwh == Decimal(3)
    # Ticks at the same power coalesce into one segment.
    assert len(ticked.segments) == 1


def test_kw_unit_input() -> None:
    integ = EnergyIntegrator()
    integ.add(at(0), "11", unit="kW")
    integ.add(at(6), "0", unit="kW")
    assert integ.energy_kwh == Decimal("1.1")


def test_short_unavailable_is_bridged_with_last_value() -> None:
    integ = EnergyIntegrator()
    integ.add(at(0), 2000)
    integ.add(at(30), "unavailable")
    integ.add(at(35), 2000)  # 5 min unavailable <= 10 min: bridged
    integ.add(at(60), 0)
    assert integ.energy_kwh == Decimal(2)
    assert integ.gaps_min == 0


def test_long_unavailable_is_not_integrated_and_recorded() -> None:
    integ = EnergyIntegrator()
    integ.add(at(0), 2000)
    integ.add(at(30), None)
    integ.tick(at(40))  # ticks do nothing while unavailable
    integ.add(at(50), 2000)  # 20 min gap
    integ.add(at(80), 0)
    assert integ.energy_kwh == Decimal(2)  # 30 min + 30 min at 2 kW
    assert integ.gaps_min == Decimal(20)


def test_gap_threshold_boundary() -> None:
    integ = EnergyIntegrator(max_gap=timedelta(minutes=10))
    integ.add(at(0), 6000)
    integ.add(at(10), "unknown")
    integ.add(at(20), 6000)  # exactly 10 min: bridged
    integ.add(at(30), 0)
    assert integ.energy_kwh == Decimal(3)
    assert integ.gaps_min == 0


def test_pause_resume() -> None:
    integ = EnergyIntegrator()
    integ.add(at(0), 3000)
    integ.pause(at(20))
    integ.add(at(25), 3000)
    integ.tick(at(30))
    integ.resume(at(40))
    integ.add(at(60), 0)
    # 20 min + 20 min at 3 kW; paused window ignored
    assert integ.energy_kwh == Decimal(2)


def test_out_of_order_sample_ignored() -> None:
    integ = EnergyIntegrator()
    integ.add(at(10), 1000)
    integ.add(at(5), 9000)
    integ.add(at(70), 0)
    assert integ.energy_kwh == Decimal(1)


def test_naive_datetime_rejected() -> None:
    integ = EnergyIntegrator()
    with pytest.raises(ValueError, match="naive"):
        integ.add(at(0).replace(tzinfo=None), 1)


def test_serialization_roundtrip_mid_integration() -> None:
    integ = EnergyIntegrator()
    integ.add(at(0), 2000)
    integ.tick(at(15))
    integ.add(at(20), None)
    restored = EnergyIntegrator.from_dict(integ.to_dict())
    restored.add(at(25), 2000)
    restored.add(at(60), 0)
    integ.add(at(25), 2000)
    integ.add(at(60), 0)
    assert restored.energy_kwh == integ.energy_kwh
    assert restored.to_dict() == integ.to_dict()


def test_segments_sum_to_energy() -> None:
    integ = EnergyIntegrator()
    for i, w in enumerate([1000, 2000, 2000, 7000, 0]):
        integ.add(at(i * 7), w)
    assert sum(s.kwh for s in integ.segments) == integ.energy_kwh
    assert integ.peak_kw == Decimal(7)
