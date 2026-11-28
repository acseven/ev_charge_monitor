"""Shared helpers for engine tests (no Home Assistant needed)."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from engine.detector import Sample

FIXTURES = Path(__file__).parent / "fixtures"
BASE = datetime(2025, 1, 16, 8, 0, tzinfo=UTC)


def at(minutes: float) -> datetime:
    """BASE + minutes."""
    return BASE + timedelta(minutes=minutes)


def close(a: Decimal, b: Decimal, tol: Decimal = Decimal("1e-9")) -> bool:
    """Decimal approximate equality (long sums carry 28-digit rounding)."""
    return abs(a - b) <= tol


def load_fixture_samples(name: str) -> list[Sample]:
    """Load an anonymised fixture as detector samples."""
    data = json.loads((FIXTURES / name).read_text())
    samples = [
        Sample(ts=datetime.fromisoformat(ts), **{key: value})
        for key, series in data["series"].items()
        for ts, value in series
    ]
    return sorted(samples, key=lambda s: s.ts)


@pytest.fixture
def fixture_samples() -> list[Sample]:
    """The anonymised AC session (synthetic date and time)."""
    return load_fixture_samples("session_2025-01-16.json")


# HA-layer tests need the HA test harness (plan 01, Q1); skip them when it is not installed.
try:
    import pytest_homeassistant  # noqa: F401
except ImportError:
    collect_ignore = ["ha"]
