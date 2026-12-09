"""Register start / end reading buttons of a meter location (value from the meter_reading box)."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .access import require_admin
from .const import DOMAIN
from .engine.meter import MeterError, ReadingKind
from .entity import EvLocationEntity
from .runtime import EvConfigEntry


@dataclass(frozen=True, kw_only=True)
class RegisterDescription(ButtonEntityDescription):
    """Which reading the button registers."""

    kind: ReadingKind


BUTTONS = (
    RegisterDescription(
        key="meter_register_start", translation_key="meter_register_start", kind=ReadingKind.START
    ),
    RegisterDescription(
        key="meter_register_end", translation_key="meter_register_end", kind=ReadingKind.END
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: EvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Two buttons per meter location."""
    runtime = entry.runtime_data
    for sid in runtime.meters:
        entities = [RegisterButton(runtime, sid, d) for d in BUTTONS]
        async_add_entities(entities, config_subentry_id=sid)


class RegisterButton(EvLocationEntity, ButtonEntity):
    """Store the typed value as the start / end reading of the target session."""

    entity_description: RegisterDescription

    async def async_press(self) -> None:
        """Register (administrator only, as add_meter_reading)."""
        await require_admin(self.hass, self._context)
        meter = self.meter
        assert meter is not None
        if meter.pending_value is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="no_value")
        try:
            meter.add_reading(self.entity_description.kind, meter.pending_value, source="dashboard")
        except MeterError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=err.key) from err
        meter.pending_value = None
        self.runtime.async_notify()
