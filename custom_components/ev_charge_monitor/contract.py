"""Km limit of a leasing or renting contract (R4): the HA side of ``engine/contract.py``.

The odometer is the vehicle's savings odometer, read as ``savings.py`` reads it (hourly
statistics, then the state history). The year-start km, the end km and the highest alert level
sent are kept in the Store (``store.contracts``), so a history purge does not lose them. They
are read once per hour; the sensors compute from them and the live odometer state.
Financial data stays in HA: no km, price or cost in logs or diagnostics.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from .const import (
    CONF_ALERT_STEP_PCT,
    CONF_CONTRACT,
    CONF_CONTRACT_END,
    CONF_CONTRACT_START,
    CONF_CONTRACT_START_KM,
    CONF_EXCESS_PRICE,
    CONF_KM_LIMIT,
    CONF_KM_LIMIT_KIND,
    CONF_ODOMETER_ENTITY,
    CONF_SAVINGS,
    CONF_UNDER_CREDIT,
    DEFAULT_ALERT_STEP_PCT,
)
from .engine.contract import (
    PACE_WINDOW,
    Contract,
    Forecast,
    LimitKind,
    Period,
    alert_level,
    forecast,
    period,
)

if TYPE_CHECKING:
    from .runtime import EvRuntime, VehicleRuntime

HOUR = timedelta(hours=1)
_KEYS = ("state", "max", "mean")  # as the savings odometer

# Texts in code (en + pt), as in alerts.py. km and cost (EV-Q43, Q5).
_TEXT = {
    "en": ("Km limit forecast", "{car}: at this pace, about {km} km above the limit on {date}."),
    "pt": (
        "Previsão do limite de km",
        "{car}: a este ritmo, cerca de {km} km acima do limite em {date}.",
    ),
}
_COST = {"en": " Cost: {cost} {currency}.", "pt": " Custo: {cost} {currency}."}


def _dec(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def parse(data: dict[str, Any]) -> tuple[Contract, str] | None:
    """The contract and the odometer of a vehicle; None when one is missing or invalid."""
    c = data.get(CONF_CONTRACT) or {}
    odometer = (data.get(CONF_SAVINGS) or {}).get(CONF_ODOMETER_ENTITY)
    try:
        contract = Contract(
            start=date.fromisoformat(c[CONF_CONTRACT_START]),
            end=date.fromisoformat(c[CONF_CONTRACT_END]),
            kind=LimitKind(c.get(CONF_KM_LIMIT_KIND, LimitKind.ANNUAL)),
            km_limit=Decimal(str(c[CONF_KM_LIMIT])),
            start_km=Decimal(str(c[CONF_CONTRACT_START_KM])),
            excess_price=_dec(c.get(CONF_EXCESS_PRICE)),
            under_credit=_dec(c.get(CONF_UNDER_CREDIT)),
            alert_step_pct=Decimal(str(c.get(CONF_ALERT_STEP_PCT, DEFAULT_ALERT_STEP_PCT))),
        )
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return None
    if not odometer or contract.end <= contract.start or contract.km_limit <= 0:
        return None
    return contract, odometer


def _hour(t: datetime) -> datetime:
    return dt_util.as_utc(t).replace(minute=0, second=0, microsecond=0)


class KmContract:
    """The contract of one vehicle: sensor values, hourly anchors, alerts."""

    def __init__(self, vehicle: VehicleRuntime, contract: Contract, odometer: str) -> None:
        self.vehicle = vehicle
        self.contract = contract
        self.odometer = odometer
        self._window_km: Decimal | None = None  # odometer 90 days ago (memory only)

    @classmethod
    def create(cls, vehicle: VehicleRuntime) -> KmContract | None:
        """None for a vehicle without a contract or without an odometer."""
        parsed = parse(dict(vehicle.data))
        return None if parsed is None else cls(vehicle, *parsed)

    @property
    def kept(self) -> dict[str, Any]:
        """Anchors and alert state in the Store; reset when the contract changes."""
        c = self.contract
        key = f"{c.start}|{c.end}|{c.kind}|{c.start_km}"
        contracts = self.vehicle.runtime.store.contracts
        kept = contracts.get(self.vehicle.id)
        if kept is None or kept.get("key") != key:
            kept = contracts[self.vehicle.id] = {"key": key}
        return kept

    def _local(self, day: date) -> datetime:
        return datetime.combine(day, time(), dt_util.get_default_time_zone())

    def _year_start_km(self, p: Period) -> Decimal | None:
        if p.start == self.contract.start:
            return self.contract.start_km
        kept = self.kept
        if kept.get("period") != p.start.isoformat():
            return None  # not read yet in this contract year
        return _dec(kept.get("year_start_km"))

    def period(self) -> Period | None:
        """The period now (local date)."""
        return period(self.contract, dt_util.now().date())

    def estimated(self) -> bool:
        """The year-start km is the first value after the anniversary, not at it."""
        p = self.period()
        return bool(p and p.start != self.contract.start and self.kept.get("estimated"))

    def forecast(self, now: datetime | None = None) -> Forecast | None:
        """Sensor values now: from the anchors and the live odometer state."""
        now = dt_util.now() if now is None else dt_util.as_local(now)
        p = period(self.contract, now.date())
        if p is None:
            return None
        state = self.vehicle.hass.states.get(self.odometer)
        odometer = None if state is None else _dec(state.state)
        if now.date() >= self.contract.end:
            odometer = _dec(self.kept.get("end_km"))  # the car may be gone; None: not read yet
        return forecast(self.contract, now, odometer, self._year_start_km(p), self._window_km)

    async def async_refresh(self) -> None:
        """Read the anchors (once per hour), then send the alert that is due."""
        from . import savings  # import cycle: savings -> importer -> runtime -> this module

        hass, c = self.vehicle.hass, self.contract
        now = dt_util.now()
        if (p := period(c, now.date())) is None:
            return
        end, kept = _hour(now), self.kept

        async def first(start: datetime) -> tuple[datetime, Decimal] | None:
            values = await savings._values(hass, self.odometer, _hour(start), end, _KEYS)
            return min(values.items()) if values else None

        if p.start != c.start and kept.get("period") != p.start.isoformat():
            # The row of the hour before ends at local midnight: its value is the year start.
            year_start = _hour(self._local(p.start) - HOUR)
            if found := await first(year_start):
                kept.update(
                    period=p.start.isoformat(),
                    year_start_km=str(found[1]),
                    estimated=found[0] != year_start,
                )
        if (
            now.date() >= c.end
            and "end_km" not in kept
            and (found := await first(self._local(c.end) - HOUR))
        ):
            kept["end_km"] = str(found[1])
        window = _hour(now - PACE_WINDOW)
        self._window_km = None
        if window > dt_util.as_utc(self._local(c.start)):
            values = await savings._values(hass, self.odometer, window, window + HOUR, _KEYS)
            self._window_km = values.get(window)
        if now.date() < c.end:
            self._alert(p, now)
        self.vehicle.runtime.store.schedule_save()

    def _alert(self, p: Period, now: datetime) -> None:
        """Push when the level is above the highest one sent in this period."""
        alerts = self.vehicle.alerts
        if not alerts.notify_target or (f := self.forecast(now)) is None:
            return
        level = alert_level(f.excess_km, p.limit, self.contract.alert_step_pct)
        kept = self.kept
        sent = kept.get("level", 0) if kept.get("level_period") == p.start.isoformat() else 0
        if level <= sent or f.excess_km is None:
            return
        title, text = _TEXT[alerts.language]
        message = text.format(car=self.vehicle.name, km=f"{f.excess_km:.0f}", date=p.end)
        if f.excess_cost is not None:
            currency = self.vehicle.hass.config.currency
            message += _COST[alerts.language].format(cost=f"{f.excess_cost:.2f}", currency=currency)
        if alerts.notify(title, message, "km"):  # not sent: try again at the next check
            kept.update(level=level, level_period=p.start.isoformat())


async def async_refresh(runtime: EvRuntime) -> None:
    """Refresh every contract; drop the Store data of vehicles without one."""
    with_contract = {vid: v.contract for vid, v in runtime.vehicles.items() if v.contract}
    for gone in set(runtime.store.contracts) - set(with_contract):
        del runtime.store.contracts[gone]
    for contract in with_contract.values():
        await contract.async_refresh()
    runtime.async_notify()
