"""Meter value box of a meter location (plan 01, section 5): type, then press a register button."""

from __future__ import annotations

from decimal import Decimal

from homeassistant.components.number import NumberEntity, NumberEntityDescription, NumberMode
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import EvLocationEntity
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
