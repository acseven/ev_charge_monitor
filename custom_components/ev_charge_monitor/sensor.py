"""Vehicle sensors (plan 01, section 2.1). Totals are recomputed from the session history."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    UnitOfEnergy,
    UnitOfLength,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import CONF_POWER_ENTITY, CONF_STATUS_ENTITY, LOCATION_UNKNOWN, SUBENTRY_LOCATION
from .engine.meter import month_summary
from .engine.models import Session, counts, hours_between, to_utc
from .entity import EvLocationEntity, EvVehicleEntity
from .meter import MeterLocation
from .runtime import EvConfigEntry, EvRuntime, VehicleRuntime, month_start

SOURCE_STATES = ["ok", "no_power", "no_status", "no_tariff"]


def _session_minutes(v: VehicleRuntime) -> Decimal | None:
    s = v.shown()
    if s is None:
        return None
    return hours_between(s.start, s.end or dt_util.utcnow()) * 60


def _source_status(v: VehicleRuntime) -> str:
    def bad(key: str) -> bool:
        state = v.hass.states.get(v.data.get(key, ""))
        return state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)

    if bad(CONF_POWER_ENTITY):
        return "no_power"
    if v.data.get(CONF_STATUS_ENTITY) and bad(CONF_STATUS_ENTITY):
        return "no_status"
    s = v.shown()
    if s is not None and s.location_id != LOCATION_UNKNOWN and s.cost is None:
        return "no_tariff"
    return "ok"


def _eta(v: VehicleRuntime) -> datetime | None:
    eta = v.alerts.eta(v.detector, dt_util.utcnow())
    # Whole minutes: the estimate moves a little at every sample.
    return None if eta is None else eta.eta.replace(second=0, microsecond=0)


def _last_end(v: VehicleRuntime) -> datetime | None:
    history = v.history()
    return history[-1].session.end if history else None


@dataclass(frozen=True, kw_only=True)
class EvSensorDescription(SensorEntityDescription):
    """Sensor with value and last_reset read from the VehicleRuntime."""

    value_fn: Callable[[VehicleRuntime], Any]
    last_reset_fn: Callable[[VehicleRuntime], datetime | None] | None = None
    monetary: bool = False
    attrs_fn: Callable[[VehicleRuntime], dict[str, Any] | None] | None = None


def _shown(attr: Callable[[Any], Any]) -> Callable[[VehicleRuntime], Any]:
    return lambda v: None if (s := v.shown()) is None else attr(s)


def _session_start(v: VehicleRuntime) -> datetime | None:
    return None if (s := v.shown()) is None else s.start


def _month(v: VehicleRuntime) -> datetime:
    return month_start(dt_util.utcnow())


SENSORS: tuple[EvSensorDescription, ...] = (
    EvSensorDescription(
        key="session_energy",
        translation_key="session_energy",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=_shown(lambda s: round(s.energy_kwh, 2)),
        last_reset_fn=_session_start,
    ),
    EvSensorDescription(
        key="session_cost",
        translation_key="session_cost",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        monetary=True,
        value_fn=_shown(lambda s: None if s.cost is None else round(s.cost.total, 2)),
        last_reset_fn=_session_start,
    ),
    EvSensorDescription(
        key="session_duration",
        translation_key="session_duration",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_display_precision=0,
        value_fn=_session_minutes,
    ),
    EvSensorDescription(
        key="session_soc_gained",
        translation_key="session_soc_gained",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        value_fn=_shown(lambda s: s.soc_gained),
    ),
    EvSensorDescription(
        key="total_energy",
        translation_key="total_energy",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,  # a delete or an implausible import can lower it
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=lambda v: round(v.totals()[0], 2),
    ),
    EvSensorDescription(
        key="total_cost",
        translation_key="total_cost",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        monetary=True,
        value_fn=lambda v: round(v.totals()[1], 2),
    ),
    EvSensorDescription(
        key="month_energy",
        translation_key="month_energy",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=lambda v: round(v.totals(_month(v))[0], 2),
        last_reset_fn=_month,
    ),
    EvSensorDescription(
        key="month_cost",
        translation_key="month_cost",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        monetary=True,
        value_fn=lambda v: round(v.totals(_month(v))[1], 2),
        last_reset_fn=_month,
    ),
    EvSensorDescription(
        key="charge_eta",
        translation_key="charge_eta",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_eta,
    ),
    EvSensorDescription(
        key="last_session_end",
        translation_key="last_session_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_last_end,
    ),
    EvSensorDescription(
        key="source_status",
        translation_key="source_status",
        device_class=SensorDeviceClass.ENUM,
        options=SOURCE_STATES,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_source_status,
    ),
    EvSensorDescription(
        key="soc_energy_deviation",
        translation_key="soc_energy_deviation",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda v: None if not (h := v.history()) else h[-1].session.soc_diff_pct,
    ),
)


@dataclass(frozen=True, kw_only=True)
class EvLocationSensorDescription(SensorEntityDescription):
    """Location sensor; ``value_fn(runtime, location_id, meter)``."""

    value_fn: Callable[[EvRuntime, str, MeterLocation | None], Any]
    attrs_fn: Callable[[MeterLocation], dict[str, Any]] | None = None
    monetary: bool = False
    meter_only: bool = False


def _month_sessions(runtime: EvRuntime, location_id: str) -> list[Session]:
    """All sessions of this month at the location: live, imported, manual, and in progress."""
    since = to_utc(month_start(dt_util.utcnow()))
    stored = runtime.store.query(location_ids={location_id}, start=since)
    live = [s for s in runtime.live_at(location_id) if to_utc(s.start) >= since]
    return [r.session for r in stored if counts(r.session)] + live


def _meter_month(
    key: str, decimals: int | None = None, minimum: Decimal | None = None
) -> Callable[[EvRuntime, str, MeterLocation | None], Any]:
    def value(runtime: EvRuntime, location_id: str, meter: MeterLocation | None) -> Any:
        assert meter is not None
        rows = meter.rows(start=to_utc(month_start(dt_util.utcnow())))
        result = month_summary(rows)[key]
        if result is None:
            return None
        if minimum is not None:
            result = max(result, minimum)
        return result if decimals is None else round(result, decimals)

    return value


LOCATION_SENSORS: tuple[EvLocationSensorDescription, ...] = (
    EvLocationSensorDescription(
        key="location_month_energy",
        translation_key="location_month_energy",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=lambda r, lid, m: round(
            sum((s.energy_kwh for s in _month_sessions(r, lid)), Decimal(0)), 2
        ),
    ),
    EvLocationSensorDescription(
        key="location_month_cost",
        translation_key="location_month_cost",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        monetary=True,
        value_fn=lambda r, lid, m: round(
            sum((s.cost.total for s in _month_sessions(r, lid) if s.cost), Decimal(0)), 2
        ),
    ),
    EvLocationSensorDescription(
        key="location_month_sessions",
        translation_key="location_month_sessions",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda r, lid, m: len(_month_sessions(r, lid)),
    ),
    EvLocationSensorDescription(
        key="meter_month_energy",
        translation_key="meter_month_energy",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        meter_only=True,
        value_fn=_meter_month("meter_kwh"),
    ),
    EvLocationSensorDescription(
        key="meter_month_losses",
        translation_key="meter_month_losses",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        meter_only=True,
        value_fn=_meter_month("losses_pct", 1, Decimal(0)),  # meter below car: 0, not negative
    ),
    EvLocationSensorDescription(
        key="meter_divergent",
        translation_key="meter_divergent",
        state_class=SensorStateClass.MEASUREMENT,
        meter_only=True,
        value_fn=_meter_month("divergent"),
    ),
    EvLocationSensorDescription(
        key="meter_to_complete",
        translation_key="meter_to_complete",
        meter_only=True,
        value_fn=lambda r, lid, m: len(m.to_complete()) if m else None,
        attrs_fn=lambda m: {
            "session_ids": [x.session.session_id for x in m.to_complete()],
            "missing": {
                x.session.session_id: m.missing(x.session.session_id) for x in m.to_complete()
            },
        },
    ),
)


def _contract(attr: str) -> Callable[[VehicleRuntime], Any]:
    """A value of the km limit forecast (R4); the vehicle has a contract."""

    def value(v: VehicleRuntime) -> Any:
        f = v.contract.forecast() if v.contract else None
        return None if f is None else getattr(f, attr)

    return value


def _contract_period_start(v: VehicleRuntime) -> datetime | None:
    p = v.contract.period() if v.contract else None
    return None if p is None else dt_util.start_of_local_day(p.start)


def _contract_attrs(v: VehicleRuntime) -> dict[str, Any] | None:
    p = v.contract.period() if v.contract else None
    if p is None or v.contract is None:
        return None
    return {
        "period_start": p.start.isoformat(),
        "period_end": p.end.isoformat(),
        "limit": float(p.limit),
        "year_start_estimated": v.contract.estimated(),
    }


def _km(key: str, attr: str, **kwargs: Any) -> EvSensorDescription:
    return EvSensorDescription(
        key=key,
        translation_key=key,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=kwargs.pop("state_class", SensorStateClass.MEASUREMENT),
        suggested_display_precision=0,
        value_fn=_contract(attr),
        **kwargs,
    )


# Km limit of a leasing / renting contract (R4); only for a vehicle with a contract.
CONTRACT_SENSORS: tuple[EvSensorDescription, ...] = (
    _km(
        "contract_km_used",
        "used",
        state_class=SensorStateClass.TOTAL,
        last_reset_fn=_contract_period_start,
        attrs_fn=_contract_attrs,
    ),
    _km("contract_km_left", "left"),
    _km("contract_km_forecast_90d", "forecast_90d"),
    _km("contract_km_forecast_avg", "forecast_avg"),
    _km("contract_excess_km", "excess_km"),
    EvSensorDescription(
        key="contract_excess_cost",
        translation_key="contract_excess_cost",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        monetary=True,
        value_fn=_contract("excess_cost"),
    ),
    EvSensorDescription(
        key="contract_max_km_day",
        translation_key="contract_max_km_day",
        native_unit_of_measurement="km/d",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=_contract("max_km_day"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: EvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Vehicle and location sensors."""
    runtime = entry.runtime_data
    for sid, vehicle in runtime.vehicles.items():
        async_add_entities(
            [
                EvSensor(vehicle, d)
                for d in SENSORS + (CONTRACT_SENSORS if vehicle.contract else ())
            ],
            config_subentry_id=sid,
        )
    for sid in runtime.subentries(SUBENTRY_LOCATION):
        meter = runtime.meters.get(sid)
        async_add_entities(
            [
                EvLocationSensor(runtime, sid, d)
                for d in LOCATION_SENSORS
                if meter is not None or not d.meter_only
            ],
            config_subentry_id=sid,
        )


class EvLocationSensor(EvLocationEntity, SensorEntity):
    """Month totals of a location; meter totals for meter locations."""

    entity_description: EvLocationSensorDescription
    _unrecorded_attributes = frozenset({"session_ids", "missing", "location_id"})

    @property
    def native_value(self) -> Any:
        """Current value."""
        return self.entity_description.value_fn(self.runtime, self.location_id, self.meter)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Currency for money, else the description's unit."""
        if self.entity_description.monetary:
            return self.hass.config.currency
        return self.entity_description.native_unit_of_measurement

    @property
    def last_reset(self) -> datetime | None:
        """Start of the month for ``total`` sensors."""
        if self.entity_description.state_class is SensorStateClass.TOTAL:
            return month_start(dt_util.utcnow())
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The location id, and the sessions to complete at a meter location."""
        fn = self.entity_description.attrs_fn
        extra = fn(self.meter) if fn and self.meter else {}
        return {"location_id": self.location_id, **extra}


class EvSensor(EvVehicleEntity, SensorEntity):
    """Value computed by the description from the VehicleRuntime."""

    entity_description: EvSensorDescription

    @property
    def native_value(self) -> Any:
        """Current value."""
        return self.entity_description.value_fn(self.vehicle)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Currency for money, else the description's unit."""
        if self.entity_description.monetary:
            return self.hass.config.currency
        return self.entity_description.native_unit_of_measurement

    @property
    def last_reset(self) -> datetime | None:
        """Start of the session / month for ``total`` sensors."""
        fn = self.entity_description.last_reset_fn
        return None if fn is None else fn(self.vehicle)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Attributes from the description (contract period of the km used)."""
        fn = self.entity_description.attrs_fn
        return None if fn is None else fn(self.vehicle)
