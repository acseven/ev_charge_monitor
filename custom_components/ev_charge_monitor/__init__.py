"""EV Charge and Monitoring: charging sessions from the car's own sensors."""

from __future__ import annotations

from datetime import datetime, timedelta
from functools import partial

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from . import contract, frontend, savings
from .backfill import async_clear, async_write, statistic_ids
from .const import DOMAIN
from .meter import EVENT_ACTION, async_handle_action_event, async_sync_meters
from .runtime import EvConfigEntry, EvRuntime
from .services import async_setup_services
from .store import EvStore

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.NUMBER,
    Platform.SENSOR,
]
REMINDER_CHECK = timedelta(minutes=10)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions (once, for all entries)."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EvConfigEntry) -> None:
    """Load the Store, build the runtime, add entities, start tracking."""
    store = EvStore(hass, entry.entry_id)
    await store.async_load()
    entry.runtime_data = runtime = EvRuntime(hass, entry, store)
    async_sync_meters(runtime)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    for vehicle in runtime.vehicles.values():
        entry.async_on_unload(vehicle.async_start())
    if runtime.meters:
        entry.async_on_unload(
            hass.bus.async_listen(EVENT_ACTION, partial(async_handle_action_event, runtime))
        )

        @callback
        def _remind(now: datetime) -> None:
            for meter in runtime.meters.values():
                meter.check_reminders(now)

        entry.async_on_unload(async_track_time_interval(hass, _remind, REMINDER_CHECK))

    runtime.async_check_new_periods()

    @callback
    def _new_day(now: datetime) -> None:
        runtime.async_notify()  # month totals of the location sensors restart on the 1st
        runtime.async_check_new_periods()

    entry.async_on_unload(async_track_time_change(hass, _new_day, hour=0, minute=0, second=1))

    @callback
    def _new_hour(now: datetime) -> None:  # after the recorder's hourly statistics
        entry.async_create_background_task(
            hass, savings.async_write(runtime), f"{DOMAIN}_savings_{entry.entry_id}"
        )
        entry.async_create_background_task(
            hass, contract.async_refresh(runtime), f"{DOMAIN}_contract_{entry.entry_id}"
        )

    entry.async_on_unload(async_track_time_change(hass, _new_hour, minute=15, second=0))
    entry.async_create_background_task(
        hass, contract.async_refresh(runtime), f"{DOMAIN}_contract_{entry.entry_id}"
    )
    # Live sessions stored before the statistics (slice 5) join the series; idempotent.
    entry.async_create_background_task(
        hass, _async_rebuild(runtime), f"{DOMAIN}_statistics_{entry.entry_id}"
    )
    known = set(statistic_ids(entry))

    async def _async_update(hass: HomeAssistant, entry: EvConfigEntry) -> None:
        # HA has no subentry removal hook: a series whose subentry is gone is cleared here.
        async_clear(hass, sorted(known - set(statistic_ids(entry))))
        hass.config_entries.async_schedule_reload(entry.entry_id)

    # Subentry add/edit/remove and options changes do not reload the entry by themselves.
    entry.async_on_unload(entry.add_update_listener(_async_update))
    await frontend.async_register(hass, str((await async_get_integration(hass, DOMAIN)).version))


async def _async_rebuild(runtime: EvRuntime) -> None:
    # Start family (N2): its row hour depends on the time zone, so a zone change would leave
    # the old row next to the new one. Cleared first; the write rebuilds it (FIFO in the recorder).
    ids = runtime.store.statistics | set(statistic_ids(runtime.entry))
    async_clear(runtime.hass, sorted(i for i in ids if i.startswith(f"{DOMAIN}:start_")))
    async_write(runtime)


async def async_unload_entry(hass: HomeAssistant, entry: EvConfigEntry) -> None:
    """Unload platforms and write the Store now."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await entry.runtime_data.store.async_save()
    frontend.async_unregister(hass)


async def async_remove_entry(hass: HomeAssistant, entry: EvConfigEntry) -> None:
    """Delete the entry's Store file (B4) and its statistics series (plan 02, 6.1)."""
    store = EvStore(hass, entry.entry_id)
    await store.async_load()  # ids written, also of subentries removed while not loaded
    async_clear(hass, sorted(store.statistics | set(statistic_ids(entry))))
    await store.async_remove()
