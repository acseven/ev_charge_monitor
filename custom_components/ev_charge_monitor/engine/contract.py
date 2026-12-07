"""Km limit of a leasing or renting contract (R4): periods, paces, forecast, alert level.

Pure Python. A contract counts by contract year (``annual``: from the anniversary of the start
date) or over the full contract (``total``). Dates are local dates; a period starts at local
midnight of its first day and ends at local midnight of its end date (exclusive).
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum

from .models import require_aware, to_utc

MIN_PACE_DAYS = 7  # fewer days of data: the pace is unknown
PACE_WINDOW = timedelta(days=90)
_DAY_S = Decimal(86400)


class LimitKind(StrEnum):
    """Limit per contract year, or one limit for the full contract."""

    ANNUAL = "annual"
    TOTAL = "total"


@dataclass(frozen=True, slots=True)
class Contract:
    """The contract of one vehicle. Money is per km, in the HA currency."""

    start: date
    end: date  # exclusive
    kind: LimitKind
    km_limit: Decimal
    start_km: Decimal  # odometer at the start date
    excess_price: Decimal | None = None
    under_credit: Decimal | None = None
    alert_step_pct: Decimal = Decimal(10)


@dataclass(frozen=True, slots=True)
class Period:
    """A contract year (or the full contract) and its limit."""

    start: date
    end: date  # exclusive
    limit: Decimal


@dataclass(frozen=True, slots=True)
class Forecast:
    """The values of the sensors. None: unknown."""

    period: Period
    used: Decimal
    left: Decimal  # negative: above the limit
    forecast_90d: Decimal | None
    forecast_avg: Decimal | None
    excess_km: Decimal | None
    excess_cost: Decimal | None  # negative: a credit
    max_km_day: Decimal | None
    ended: bool


def _anniversary(start: date, years: int) -> date:
    """``start`` plus ``years``; 29 February is 28 February in other years."""
    try:
        return start.replace(year=start.year + years)
    except ValueError:
        return start.replace(year=start.year + years, day=28)


def period(contract: Contract, today: date) -> Period | None:
    """The period that contains ``today``; after the end, the last one; before the start: None.

    A short last contract year (annual kind) has the limit prorated by days (EV-Q43, Q3).
    """
    if today < contract.start:
        return None
    if contract.kind is LimitKind.TOTAL:
        return Period(contract.start, contract.end, contract.km_limit)
    day = min(today, contract.end - timedelta(days=1))
    years = day.year - contract.start.year
    if _anniversary(contract.start, years) > day:
        years -= 1
    start = _anniversary(contract.start, years)
    full_end = _anniversary(contract.start, years + 1)
    end = min(full_end, contract.end)
    limit = contract.km_limit
    if end < full_end:
        limit = limit * (end - start).days / (full_end - start).days
    return Period(start, end, limit)


def pace(km_now: Decimal, km_then: Decimal, days: Decimal) -> Decimal | None:
    """Km per day; None with fewer than MIN_PACE_DAYS days or a lower odometer now."""
    if days < MIN_PACE_DAYS or km_now < km_then:
        return None
    return (km_now - km_then) / days


def _days(a: datetime, b: datetime) -> Decimal:
    return Decimal(str((to_utc(b) - to_utc(a)).total_seconds())) / _DAY_S


def _at(day: date, now: datetime) -> datetime:
    return datetime.combine(day, time(), now.tzinfo)


def forecast(
    contract: Contract,
    now: datetime,
    odometer: Decimal | None,
    year_start_km: Decimal | None,
    km_window_start: Decimal | None,
) -> Forecast | None:
    """Sensor values at ``now`` (aware, local time zone: the dates are local).

    ``odometer``: now, or at the contract end once it has ended. ``year_start_km``: at the
    period start. ``km_window_start``: 90 days ago (None: unknown). Excess and cost use the
    90-day pace (EV-Q43, Q2), which falls back to the average pace since the contract start.
    """
    require_aware(now)
    p = period(contract, now.date())
    if p is None or odometer is None or year_start_km is None or odometer < year_start_km:
        return None
    used = odometer - year_start_km
    left = p.limit - used
    if now.date() >= contract.end:
        return Forecast(p, used, left, used, used, *_excess(contract, p, used), None, True)
    start = _at(contract.start, now)
    days_left = _days(now, _at(p.end, now))
    avg = pace(odometer, contract.start_km, _days(start, now))
    window = max(to_utc(now) - PACE_WINDOW, to_utc(start))
    base = contract.start_km if window == to_utc(start) else km_window_start
    recent = None if base is None else pace(odometer, base, _days(window, now))
    if recent is None:
        recent = avg
    f90 = None if recent is None else used + recent * days_left
    favg = None if avg is None else used + avg * days_left
    excess, cost = _excess(contract, p, f90) if f90 is not None else (None, None)
    max_day = max(Decimal(0), left) / max(Decimal(1), days_left)
    return Forecast(p, used, left, f90, favg, excess, cost, max_day, False)


def _excess(contract: Contract, p: Period, km: Decimal) -> tuple[Decimal, Decimal | None]:
    """(excess km, cost): above the limit at the excess price; under it at the credit, if any.

    Each sign on its own: no price, no cost above the limit; no credit, 0 under it (None when
    the contract has no money at all).
    """
    diff = km - p.limit
    price, credit = contract.excess_price, contract.under_credit
    if diff > 0:
        return diff, None if price is None else diff * price
    if credit:
        return Decimal(0), diff * credit
    return Decimal(0), None if price is None and credit is None else Decimal(0)


def alert_level(excess_km: Decimal | None, limit: Decimal, step_pct: Decimal) -> int:
    """0: no excess; 1: above 0; then one more level at each ``step_pct`` % of the limit."""
    if excess_km is None or excess_km <= 0:
        return 0
    if step_pct <= 0 or limit <= 0:
        return 1
    return 1 + int(excess_km / (limit * step_pct / 100))
