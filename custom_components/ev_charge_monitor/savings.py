"""Savings vs a diesel car (R5): one external statistic per vehicle, in currency per UTC hour.

hour = km driven in the hour x L/100 km / 100 x fuel price - the EV cost of that hour (the
same spread as the cost statistic). Only for a vehicle with consumption, a price (fixed or an
entity) and an odometer. Rebuilt in full from the first stored session of the vehicle.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    statistics_during_period,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from . import backfill
from .const import (
    CONF_DIESEL_L_100KM,
    CONF_FUEL_PRICE,
    CONF_FUEL_PRICE_ENTITY,
    CONF_ODOMETER_ENTITY,
    CONF_SAVINGS,
    DOMAIN,
    SUBENTRY_VEHICLE,
)
from .engine.models import counts
from .importer import _read

if TYPE_CHECKING:
    from .runtime import EvRuntime

HOUR = timedelta(hours=1)
MAX_KM_PER_HOUR = Decimal(300)  # more in one hour: a bad reading (e.g. 0 at restart), not driving


@dataclass(frozen=True)
class Settings:
    """The savings settings of one vehicle; ``parse`` gives None when one is missing."""

    consumption: Decimal  # L/100 km
    price: Decimal | None  # fixed, per L
    price_entity: str | None
    odometer: str  # km

    @classmethod
    def parse(cls, data: dict[str, Any]) -> Settings | None:
        """No consumption, no price (fixed or entity) or no odometer: no savings."""
        s = data.get(CONF_SAVINGS) or {}
        consumption, price = _dec(s.get(CONF_DIESEL_L_100KM)), _dec(s.get(CONF_FUEL_PRICE))
        entity, odometer = s.get(CONF_FUEL_PRICE_ENTITY), s.get(CONF_ODOMETER_ENTITY)
        if not consumption or not odometer or (price is None and not entity):
            return None
        return cls(consumption, price, entity, odometer)


def statistic_id(vehicle_id: str) -> str:
    """Generic id: subentry id only (lowered for the recorder)."""
    return backfill.statistic_id(SUBENTRY_VEHICLE, vehicle_id, backfill.SAVINGS)


def hourly_savings(
    hours: Iterable[datetime],
    odometer: dict[datetime, Decimal],
    prices: dict[datetime, Decimal],
    settings: Settings,
    cost: dict[datetime, Decimal],
) -> dict[datetime, Decimal]:
    """Savings per hour. ``odometer`` and ``prices``: the value at the end of the hour, if known.

    km = the odometer rise since the last known value (no value: 0 km; the km of a gap count
    in the first hour with a value). A lower value (reset, new car) or a rise of more than
    MAX_KM_PER_HOUR gives 0 km and restarts from that value.
    Price: the entity's value in that hour, else the fixed price, else the last entity value.
    """
    out: dict[datetime, Decimal] = {}
    last_km: Decimal | None = None
    last_price: Decimal | None = None
    for h in hours:
        km = Decimal(0)
        if (value := odometer.get(h)) is not None:
            if last_km is not None and last_km < value <= last_km + MAX_KM_PER_HOUR:
                km = value - last_km
            last_km = value
        if h in prices:
            last_price = prices[h]
        price = prices.get(h, settings.price if settings.price is not None else last_price)
        fuel = km * settings.consumption / 100 * price if price is not None else Decimal(0)
        out[h] = fuel - cost.get(h, Decimal(0))
    return out


async def async_write(runtime: EvRuntime) -> None:
    """Rewrite the savings statistics, one write at a time (see ``_write``).

    Each write reads the cost hours, then awaits the sources. A write that began before a
    session was deleted would finish after the newer one and bring back the old rows.
    """
    async with runtime.savings_lock:
        await _write(runtime)


async def _write(runtime: EvRuntime) -> None:
    """Rewrite the savings statistic of every vehicle; clear it where the settings are gone.

    The odometer and price values used are kept in the Store: an hour whose source data is
    gone (history purged) keeps its value; an hour with source data uses the source.
    ponytail: a full rewrite each time (one row per hour since the first session), and the
    kept values grow by one per hour; write and keep only the new hours if this gets slow.
    """
    hass, store = runtime.hass, runtime.store
    end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)  # complete hours only
    for gone in set(store.savings) - set(runtime.vehicles):
        del store.savings[gone]
    for vid, vehicle in runtime.vehicles.items():
        stat = statistic_id(vid)
        settings = Settings.parse(dict(vehicle.data))
        cost = _cost_hours(runtime, vid)
        if settings is None or not cost:
            if stat in store.statistics:
                get_instance(hass).async_clear_statistics([stat])
                store.statistics.discard(stat)
            store.savings.pop(vid, None)
            store.schedule_save()
            continue
        start = min(cost)
        hours = [start + i * HOUR for i in range(int((end - start) / HOUR))]
        if not hours:
            continue
        kept = store.savings.get(vid, {})
        if stat in store.statistics and kept.get("start", start.isoformat()) < start.isoformat():
            # the first session went (deleted, implausible): rows before the new start must go
            get_instance(hass).async_clear_statistics([stat])
        odometer = _kept(kept, "odometer", settings.odometer, start) | await _values(
            hass, settings.odometer, start, end, ("state", "max", "mean")
        )
        prices = (
            _kept(kept, "price", settings.price_entity, start)
            | await _values(hass, settings.price_entity, start, end, ("mean", "state", "max"))
            if settings.price_entity
            else {}
        )
        store.savings[vid] = {
            "start": start.isoformat(),
            "odometer": [settings.odometer, {h.isoformat(): str(v) for h, v in odometer.items()}],
            "price": [settings.price_entity, {h.isoformat(): str(v) for h, v in prices.items()}],
        }
        rows, total = [], Decimal(0)
        for h, value in hourly_savings(hours, odometer, prices, settings, cost).items():
            total += value
            rows.append(StatisticData(start=h, state=float(value), sum=float(total)))
        metadata = StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=f"{vehicle.name} savings",
            source=DOMAIN,
            statistic_id=stat,
            unit_class=None,
            unit_of_measurement=hass.config.currency,
        )
        async_add_external_statistics(hass, metadata, rows)
        store.statistics.add(stat)
        store.schedule_save()


def _kept(kept: dict[str, Any], key: str, entity_id: str | None, start: datetime):
    """Values kept for this entity from ``start`` on (none if the entity changed)."""
    entity, values = kept.get(key, [None, {}])
    if entity != entity_id:
        return {}
    return {h: Decimal(v) for k, v in values.items() if (h := datetime.fromisoformat(k)) >= start}


def _cost_hours(runtime: EvRuntime, vehicle_id: str) -> dict[datetime, Decimal]:
    """EV cost per hour of the vehicle's counted sessions (the cost statistic's rows)."""
    cost: dict[datetime, Decimal] = defaultdict(Decimal)
    for rec in runtime.store.sessions:
        if rec.vehicle_id == vehicle_id and counts(rec.session):
            hours = backfill.stored_hours(rec)
            for h, value in backfill.session_cost_hours(rec.session, hours).items():
                cost[datetime.fromisoformat(h)] += value
    return cost


async def _values(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime, keys: tuple[str, ...]
) -> dict[datetime, Decimal]:
    """Value of the entity at the end of each hour: its hourly statistics, else its history."""
    return await get_instance(hass).async_add_executor_job(
        _read_values, hass, entity_id, start, end, keys
    )


def _read_values(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime, keys: tuple[str, ...]
) -> dict[datetime, Decimal]:
    """Runs in the executor. The statistics win; the state history fills the other hours."""
    out: dict[datetime, Decimal] = {}
    states = _read(hass, entity_id, start, end, attributes=False)
    pending: State | None = next(states, None)
    value: Decimal | None = None
    for h in (start + i * HOUR for i in range(int((end - start) / HOUR))):
        while pending is not None and pending.last_changed < h + HOUR:
            value = _dec(pending.state)  # unavailable / unknown: no value from then on
            pending = next(states, None)
        if value is not None:
            out[h] = value
    stats = statistics_during_period(hass, start, end, {entity_id}, "hour", None, set(keys))
    for row in stats.get(entity_id, []):
        found = next((row.get(k) for k in keys if row.get(k) is not None), None)
        if found is not None:
            out[dt_util.utc_from_timestamp(row["start"])] = Decimal(str(found))
    return out


def _dec(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None
