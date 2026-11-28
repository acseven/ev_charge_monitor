"""Implausible imported sessions: average power above the import limit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from custom_components.ev_charge_monitor.engine.models import (
    Session,
    SessionFlag,
    avg_kw,
    counts,
    implausible,
)

T0 = datetime(2026, 11, 1, 10, tzinfo=UTC)


def _s(kwh: str, minutes: float) -> Session:
    return Session(start=T0, end=T0 + timedelta(minutes=minutes), energy_kwh=Decimal(kwh))


@pytest.mark.parametrize(
    ("kwh", "minutes", "kw", "flagged"),
    [
        ("10", 60, Decimal(10), False),
        ("30", 60, Decimal(30), True),
        ("22", 60, Decimal(22), False),  # exactly at the limit: plausible
        ("47", 35, Decimal(47) / (Decimal(35) / 60), True),  # DC: 80 kW
        ("5", 0, None, True),  # energy with no duration
        ("0", 0, None, False),  # nothing to doubt
    ],
)
def test_implausible(kwh: str, minutes: float, kw: Decimal | None, flagged: bool) -> None:
    s = _s(kwh, minutes)
    assert avg_kw(s) == kw
    assert implausible(s, Decimal(22)) is flagged


def test_counts() -> None:
    s = _s("10", 60)
    assert counts(s)
    s.flags.add(SessionFlag.IMPLAUSIBLE)
    assert not counts(s)
