"""Tests for models and serialization."""

import json
from datetime import timedelta
from decimal import Decimal

import pytest
from engine.models import (
    CostBreakdown,
    CostLine,
    EnergySegment,
    EnergySource,
    Session,
    SessionFlag,
    dt_from_str,
    hours_between,
)

from .conftest import at


def make_session() -> Session:
    return Session(
        start=at(0),
        end=at(90),
        energy_kwh=Decimal("12.345"),
        soc_start=40.0,
        soc_end=55.0,
        location_id="office",
        tariff_split={"normal": Decimal("12.345")},
        cost=CostBreakdown(
            lines=(CostLine("energy", "Energy", Decimal("2.469")),), monthly_share=Decimal("1.5")
        ),
        energy_source=EnergySource.MANUAL,
        gaps_min=Decimal(3),
        flags={SessionFlag.MERGED, SessionFlag.GAPS},
        soc_energy_kwh=Decimal("11.85"),
        peak_power_kw=Decimal("7.4"),
        segments=[EnergySegment(at(0), at(90), Decimal("8.23"))],
    )


def test_session_roundtrip_json() -> None:
    s = make_session()
    data = json.loads(json.dumps(s.to_dict(include_segments=True)))
    restored = Session.from_dict(data)
    assert restored == s
    assert restored.cost is not None
    assert restored.cost.total_with_monthly == Decimal("3.969")


def test_session_to_dict_without_segments() -> None:
    data = make_session().to_dict()
    assert "segments" not in data
    assert Session.from_dict(data).segments == []
    assert data["flags"] == ["gaps", "merged"]


def test_session_derived_values() -> None:
    s = make_session()
    assert s.duration == timedelta(minutes=90)
    assert s.duration_min == 90
    assert s.soc_gained == 15
    assert s.soc_diff_pct is not None
    assert round(s.soc_diff_pct, 2) == Decimal("4.18")
    in_progress = Session(start=at(0))
    assert in_progress.duration is None
    assert in_progress.duration_min is None
    assert in_progress.soc_gained is None
    assert in_progress.soc_diff_pct is None


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValueError, match="naive"):
        Session(start=at(0).replace(tzinfo=None)).to_dict()
    with pytest.raises(ValueError, match="naive"):
        dt_from_str("2025-01-16T08:00:00")


def test_hours_between_exact() -> None:
    assert hours_between(at(0), at(90)) == Decimal("1.5")
    assert EnergySegment(at(0), at(30), Decimal(7)).kwh == Decimal("3.5")
