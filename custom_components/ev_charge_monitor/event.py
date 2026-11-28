"""Session event entity: session_started / session_ended."""

from __future__ import annotations

from homeassistant.components.event import EventEntity, EventEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .engine.costs import to_cents
from .engine.detector import DetectorEvent, EventKind
from .entity import EvVehicleEntity
from .runtime import EvConfigEntry

SESSION = EventEntityDescription(
    key="session",
    translation_key="session",
    event_types=["session_started", "session_ended"],
)
_TYPES = {EventKind.STARTED: "session_started", EventKind.ENDED: "session_ended"}


async def async_setup_entry(
    hass: HomeAssistant, entry: EvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """One session event per vehicle."""
    for sid, vehicle in entry.runtime_data.vehicles.items():
        async_add_entities([SessionEvent(vehicle, SESSION)], config_subentry_id=sid)


class SessionEvent(EvVehicleEntity, EventEntity):
    """Fires when a session starts or ends (EventEntity restores the last event itself)."""

    @callback
    def _on_update(self, event: DetectorEvent | None) -> None:
        if event is None or (event_type := _TYPES.get(event.kind)) is None:
            return
        s = event.session
        attrs = {"location": self.vehicle.runtime.location_name(self.vehicle.location_id)}
        if event.kind is EventKind.ENDED:
            attrs = {
                "location": self.vehicle.runtime.location_name(s.location_id),
                "energy_kwh": float(round(s.energy_kwh, 3)),
                "cost": None if s.cost is None else float(to_cents(s.cost.total)),
                "currency": self.hass.config.currency,
                "duration_min": None if s.duration_min is None else round(float(s.duration_min)),
                "soc_gained": s.soc_gained,
            }
        self._trigger_event(event_type, attrs)
        self.async_write_ha_state()
