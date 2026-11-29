"""Base entities: one device per vehicle / location subentry, unique_id = f"{subentry_id}_{key}"."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription

from .const import DOMAIN
from .engine.detector import DetectorEvent
from .meter import MeterLocation
from .runtime import EvRuntime, VehicleRuntime


class EvVehicleEntity(Entity):
    """Entity of a vehicle device, updated by its VehicleRuntime."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, vehicle: VehicleRuntime, description: EntityDescription) -> None:
        self.vehicle = vehicle
        self.entity_description = description
        self._attr_unique_id = f"{vehicle.id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, vehicle.id)},
            name=vehicle.name,
            entry_type=DeviceEntryType.SERVICE,
            manufacturer="EV Charge and Monitoring",
        )

    async def async_added_to_hass(self) -> None:
        """Follow the runtime."""
        await super().async_added_to_hass()
        self.async_on_remove(self.vehicle.async_add_listener(self._on_update))
        # An import, a manual session or a delete changes the totals with no car sample.
        self.async_on_remove(self.vehicle.runtime.async_add_listener(self.async_write_ha_state))

    @callback
    def _on_update(self, event: DetectorEvent | None) -> None:
        self.async_write_ha_state()


class EvLocationEntity(Entity):
    """Entity of a location device; updated when sessions or meter readings change."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self, runtime: EvRuntime, location_id: str, description: EntityDescription
    ) -> None:
        self.runtime = runtime
        self.location_id = location_id
        self.meter: MeterLocation | None = runtime.meters.get(location_id)
        self.entity_description = description
        self._attr_unique_id = f"{location_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, location_id)},
            name=runtime.location_name(location_id),
            entry_type=DeviceEntryType.SERVICE,
            manufacturer="EV Charge and Monitoring",
        )

    async def async_added_to_hass(self) -> None:
        """Follow the runtime."""
        await super().async_added_to_hass()
        self.async_on_remove(self.runtime.async_add_listener(self.async_write_ha_state))
