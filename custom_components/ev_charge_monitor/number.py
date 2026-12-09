"""Meter value box of a meter location (plan 01, section 5): type, then press a register button."""

from __future__ import annotations

from decimal import Decimal

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .access import require_admin
from .const import DOMAIN
from .entity import EvLocationEntity, EvVehicleEntity
from .runtime import EvConfigEntry

DESCRIPTION = NumberEntityDescription(
    key="meter_reading",
    translation_key="meter_reading",
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    native_min_value=0,
    native_max_value=10_000_000,
    mode=NumberMode.BOX,
)


async def async_setup_entry(
    hass: HomeAssistant, entry: EvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """One box per meter location."""
    runtime = entry.runtime_data
    for sid in runtime.meters:
        async_add_entities([MeterValue(runtime, sid, DESCRIPTION)], config_subentry_id=sid)
    for vid, vehicle in runtime.vehicles.items():
        async_add_entities([LastSessionCost(vehicle, COST_DESCRIPTION)], config_subentry_id=vid)


class MeterValue(EvLocationEntity, NumberEntity):
    """Value to register; empty until typed (not stored, ponytail: not restored after restart)."""

    @property
    def native_step(self) -> float:
        """Meter resolution."""
        assert self.meter is not None
        return 10**-self.meter.decimals

    @property
    def native_value(self) -> float | None:
        """Typed value."""
        assert self.meter is not None
        value = self.meter.pending_value
        return None if value is None else float(value)

    async def async_set_native_value(self, value: float) -> None:
        """Keep the value for the register buttons."""
        assert self.meter is not None
        self.meter.pending_value = Decimal(str(value))
        self.async_write_ha_state()


COST_DESCRIPTION = NumberEntityDescription(
    key="last_session_cost",
    translation_key="last_session_cost",
    device_class=NumberDeviceClass.MONETARY,
    native_min_value=0,
    native_max_value=1_000_000,
    native_step=0.01,
    mode=NumberMode.BOX,
)


class LastSessionCost(EvVehicleEntity, NumberEntity):
    """Cost of the last finished session; typing a value overwrites it (cost only)."""

    @property
    def native_unit_of_measurement(self) -> str:
        """Home currency."""
        return self.hass.config.currency

    def _last(self):
        history = self.vehicle.history()
        return history[-1] if history else None

    @property
    def available(self) -> bool:
        """Needs a finished session that has a cost."""
        rec = self._last()
        return rec is not None and rec.session.cost is not None

    @property
    def native_value(self) -> float | None:
        """Cost now (typed or computed)."""
        rec = self._last()
        return None if rec is None or rec.session.cost is None else float(rec.session.cost.total)

    async def async_set_native_value(self, value: float) -> None:
        """Overwrite the cost of the last session (administrator only, as set_session_cost)."""
        await require_admin(self.hass, self._context)
        if (rec := self._last()) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="session_not_found"
            )
        await self.vehicle.runtime.async_set_session_cost(rec, Decimal(str(value)))
