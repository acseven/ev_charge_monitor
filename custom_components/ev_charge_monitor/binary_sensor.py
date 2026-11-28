"""Charging binary sensor."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import EvVehicleEntity
from .runtime import EvConfigEntry

CHARGING = BinarySensorEntityDescription(
    key="charging",
    translation_key="charging",
    device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
)


async def async_setup_entry(
    hass: HomeAssistant, entry: EvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """One charging sensor per vehicle."""
    for sid, vehicle in entry.runtime_data.vehicles.items():
        async_add_entities([ChargingSensor(vehicle, CHARGING)], config_subentry_id=sid)


class ChargingSensor(EvVehicleEntity, BinarySensorEntity):
    """On while the detector says the car charges."""

    @property
    def is_on(self) -> bool:
        """Charging now."""
        return self.vehicle.detector.is_charging
