"""Tests for the km limit contract (R4): contract years, paces, forecast, alert levels."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from engine.contract import (
    MIN_PACE_DAYS,
    Contract,
    LimitKind,
    alert_level,
    forecast,
    pace,
    period,
)


def _contract(
    start: date = date(2025, 3, 10),
    end: date = date(2028, 3, 10),
    kind: LimitKind = LimitKind.ANNUAL,
) -> Contract:
    return Contract(
        start=start, end=end, kind=kind, km_limit=Decimal(15000), start_km=Decimal(1200)
    )


@pytest.mark.parametrize(
    ("today", "start", "end"),
    [
        (date(2025, 3, 10), date(2025, 3, 10), date(2026, 3, 10)),  # first day
        (date(2026, 3, 9), date(2025, 3, 10), date(2026, 3, 10)),  # last day of year 0
        (date(2026, 3, 10), date(2026, 3, 10), date(2027, 3, 10)),  # anniversary
        (date(2027, 12, 31), date(2027, 3, 10), date(2028, 3, 10)),  # not the calendar year
    ],
)
def test_annual_period_follows_the_anniversary(today: date, start: date, end: date) -> None:
    p = period(_contract(), today)
    assert p is not None
    assert (p.start, p.end) == (start, end)
    assert p.limit == Decimal(15000)


def test_leap_day_start_uses_28_february() -> None:
    c = _contract(start=date(2024, 2, 29), end=date(2028, 2, 29))
    p = period(c, date(2025, 3, 1))
    assert p is not None
    assert (p.start, p.end) == (date(2025, 2, 28), date(2026, 2, 28))
    p = period(c, date(2028, 2, 28))
    assert p is not None
    assert (p.start, p.end) == (date(2027, 2, 28), date(2028, 2, 29))  # leap year again


def test_last_year_is_cut_at_the_contract_end() -> None:
    c = _contract(end=date(2027, 9, 10))  # 2.5 years
    p = period(c, date(2027, 5, 1))
    assert p is not None
    assert (p.start, p.end) == (date(2027, 3, 10), date(2027, 9, 10))


def test_total_limit_is_one_period() -> None:
    c = _contract(kind=LimitKind.TOTAL)
    p = period(c, date(2027, 1, 1))
    assert p is not None
    assert (p.start, p.end) == (date(2025, 3, 10), date(2028, 3, 10))
    assert p.limit == Decimal(15000)


def test_before_the_start_no_period() -> None:
    assert period(_contract(), date(2025, 3, 9)) is None


@pytest.mark.parametrize("today", [date(2028, 3, 10), date(2030, 1, 1)])
def test_after_the_end_the_last_period_stays(today: date) -> None:
    p = period(_contract(), today)
    assert p is not None
    assert (p.start, p.end) == (date(2027, 3, 10), date(2028, 3, 10))


def test_pace_needs_seven_days() -> None:
    assert MIN_PACE_DAYS == 7
    assert pace(Decimal(1300), Decimal(1200), Decimal("6.9")) is None
    assert pace(Decimal(1200), Decimal(1200), Decimal(0)) is None
    assert pace(Decimal(1900), Decimal(1200), Decimal(7)) == Decimal(100)


def test_pace_unknown_when_the_odometer_goes_down() -> None:
    assert pace(Decimal(100), Decimal(1200), Decimal(30)) is None


def test_short_last_year_prorates_the_limit() -> None:
    """Annual kind (EV-Q43, Q3): a last year of 184 days of 366 has 184/366 of the limit."""
    p = period(_contract(end=date(2027, 9, 10)), date(2027, 5, 1))
    assert p is not None
    assert p.limit == Decimal(15000) * 184 / 366


# Total kind (the founder's case): 45 000 km over 3 years, 1096 days.
TOTAL = Contract(
    start=date(2025, 3, 10),
    end=date(2028, 3, 10),
    kind=LimitKind.TOTAL,
    km_limit=Decimal(45000),
    start_km=Decimal(1200),
    excess_price=Decimal("0.10"),
)
START = datetime(2025, 3, 10, tzinfo=UTC)
DAY = timedelta(days=1)


def _at(days: int, used: int, window_rate: int | None = None, contract: Contract = TOTAL):
    """Forecast ``days`` after the start with ``used`` km; km 90 days ago from a rate."""
    odo = contract.start_km + used
    window = None if window_rate is None else odo - 90 * window_rate
    return forecast(contract, START + days * DAY, odo, contract.start_km, window)


def test_total_forecast_both_paces() -> None:
    """400 days, 16 000 km: average 40 km/day, last 90 days 50 km/day; 696 days left."""
    f = _at(400, 16000, 50)
    assert f is not None
    assert (f.used, f.left) == (16000, 29000)
    assert f.forecast_avg == 16000 + 40 * 696
    assert f.forecast_90d == 16000 + 50 * 696  # 50 800
    assert f.excess_km == 5800  # the 90-day pace (EV-Q43, Q2)
    assert f.excess_cost == Decimal("580.0")
    assert f.max_km_day == Decimal(29000) / 696
    assert not f.ended


def test_under_the_limit_credit_or_zero() -> None:
    """30 km/day: 36 880 km, 8 120 under; a credit is negative, no credit is 0."""
    with_credit = replace(TOTAL, under_credit=Decimal("0.05"))
    f = _at(400, 16000, 30, with_credit)
    assert f is not None
    assert f.excess_km == 0
    assert f.excess_cost == Decimal("-406.00")
    f = _at(400, 16000, 30)
    assert f is not None
    assert f.excess_cost == 0


def test_no_price_no_cost() -> None:
    f = _at(400, 16000, 50, replace(TOTAL, excess_price=None))
    assert f is not None
    assert f.excess_cost is None
    assert f.excess_km == 5800


def test_credit_without_excess_price() -> None:
    """Each sign on its own: a credit works without an excess price (review #36, 7)."""
    credit_only = replace(TOTAL, excess_price=None, under_credit=Decimal("0.05"))
    f = _at(400, 16000, 30, credit_only)
    assert f is not None
    assert f.excess_cost == Decimal("-406.00")
    f = _at(400, 16000, 50, credit_only)
    assert f is not None
    assert f.excess_cost is None  # above the limit, no price


def test_no_value_90_days_ago_uses_the_average_pace() -> None:
    f = _at(400, 16000)
    assert f is not None
    assert f.forecast_90d == f.forecast_avg == 16000 + 40 * 696


def test_window_starts_at_the_contract_start() -> None:
    """30 days in: the window is the 30 days since the start, from the start km."""
    f = _at(30, 1500, 999)  # the value 90 days ago is not used
    assert f is not None
    assert f.forecast_90d == f.forecast_avg == 1500 + 50 * (1096 - 30)


def test_first_days_no_forecast() -> None:
    f = _at(5, 300)
    assert f is not None
    assert f.used == 300
    assert f.forecast_90d is f.forecast_avg is f.excess_km is f.excess_cost is None
    assert f.max_km_day == Decimal(44700) / 1091


def test_after_the_end_values_freeze() -> None:
    f = _at(1096, 47000, 50)
    assert f is not None
    assert f.ended
    assert f.forecast_90d == f.forecast_avg == 47000
    assert f.excess_km == 2000
    assert f.excess_cost == Decimal("200.0")
    assert f.max_km_day is None


def test_no_forecast_before_start_or_below_year_start() -> None:
    assert forecast(TOTAL, START - DAY, Decimal(1200), Decimal(1200), None) is None
    assert forecast(TOTAL, START + 10 * DAY, Decimal(1000), Decimal(1200), None) is None
    assert forecast(TOTAL, START + 10 * DAY, None, Decimal(1200), None) is None
    assert forecast(TOTAL, START + 10 * DAY, Decimal(1300), None, None) is None


def test_last_day_max_km_per_day() -> None:
    """Less than one day left: the km left, not more (divided by 1)."""
    f = forecast(TOTAL, START + 1095.5 * DAY, Decimal(41200), Decimal(1200), None)
    assert f is not None
    assert f.max_km_day == 5000


@pytest.mark.parametrize(
    ("excess", "step", "level"),
    [
        (None, 10, 0),
        (Decimal(0), 10, 0),
        (Decimal(1), 10, 1),
        (Decimal(4499), 10, 1),
        (Decimal(4500), 10, 2),  # 10 % of 45 000
        (Decimal(9000), 10, 3),
        (Decimal(9000), 0, 1),  # 0: the first alert only
    ],
)
def test_alert_level(excess: Decimal | None, step: int, level: int) -> None:
    assert alert_level(excess, Decimal(45000), Decimal(step)) == level
