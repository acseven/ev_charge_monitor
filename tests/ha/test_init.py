"""Setup, entities, session end to end, restart, diagnostics."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.ev_charge_monitor.const import DOMAIN, LOCATION_UNKNOWN
from custom_components.ev_charge_monitor.diagnostics import async_get_config_entry_diagnostics
from custom_components.ev_charge_monitor.engine.detector import Phase

from .conftest import (
    AWAY,
    LOCATION_ID,
    OFFICE,
    POWER,
    SOC,
    STATUS,
    TARIFF_ID,
    TRACKER,
    VEHICLE_ID,
    advance,
    charge,
    set_car,
)

KEYS = {
    "charging",
    "session_energy",
    "session_cost",
    "session_duration",
    "session_soc_gained",
    "total_energy",
    "total_cost",
    "month_energy",
    "month_cost",
    "charge_eta",
    "last_session_end",
    "source_status",
    "last_session_cost",
    "soc_energy_deviation",
    "session",
}


def _state(hass: HomeAssistant, key: str):
    entity_id = er.async_get(hass).async_get_entity_id(
        {"charging": "binary_sensor", "session": "event"}.get(key, "sensor"),
        DOMAIN,
        f"{VEHICLE_ID}_{key}",
    )
    assert entity_id, key
    return hass.states.get(entity_id)


async def test_setup_entities_and_device(hass: HomeAssistant, entry) -> None:
    """Vehicle entities on the vehicle device; month totals on the location device (no meter)."""
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    location_keys = {"location_month_energy", "location_month_cost", "location_month_sessions"}
    assert {e.unique_id for e in entities} == {f"{VEHICLE_ID}_{k}" for k in KEYS} | {
        f"{LOCATION_ID}_{k}" for k in location_keys
    }
    assert {e.config_subentry_id for e in entities} == {VEHICLE_ID, LOCATION_ID}
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, VEHICLE_ID), entry.entry_id)
    assert device.entry_type is dr.DeviceEntryType.SERVICE
    assert _state(hass, "source_status").state == "ok"

    await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_session_end_to_end(hass: HomeAssistant, entry, freezer) -> None:
    """7 kW for 60 min at the office: 7 kWh, 0.16 €/kWh, totals and event."""
    set_car(hass, power=7000, status="Charging", soc=50)
    await hass.async_block_till_done()
    await advance(hass, freezer, 2)
    assert _state(hass, "charging").state == "on"
    assert _state(hass, "session").attributes["event_type"] == "session_started"

    await charge(hass, freezer, minutes=58)
    assert _state(hass, "charging").state == "off"
    ended = _state(hass, "session")
    assert ended.attributes["event_type"] == "session_ended"
    assert ended.attributes["location"] == "Office"

    store = entry.runtime_data.store
    assert len(store.sessions) == 1
    session = store.sessions[0].session
    assert session.location_id == LOCATION_ID
    assert abs(float(session.energy_kwh) - 7.0) < 0.15
    assert abs(float(_state(hass, "total_energy").state) - 7.0) < 0.15
    assert abs(float(_state(hass, "month_cost").state) - 1.12) < 0.03
    assert _state(hass, "total_cost").attributes["unit_of_measurement"] == hass.config.currency
    assert _state(hass, "last_session_end").state not in ("unknown", "unavailable")


async def test_location_other_and_unknown(hass: HomeAssistant, entry, freezer) -> None:
    """Outside all zones -> other; tracker unavailable -> unknown."""
    await charge(hass, freezer, where=AWAY)
    await charge(hass, freezer, where=None)
    locations = [r.session.location_id for r in entry.runtime_data.store.sessions]
    assert locations == ["other", "unknown"]


async def test_restart_keeps_session(hass: HomeAssistant, entry, freezer) -> None:
    """A reload during a session continues it (flag restored)."""
    set_car(hass, power=7000, status="Charging", soc=50)
    await hass.async_block_till_done()
    await advance(hass, freezer, 30)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await charge(hass, freezer, minutes=30)
    sessions = entry.runtime_data.store.sessions
    assert len(sessions) == 1
    assert "restored" in sessions[0].session.flags


async def test_diagnostics_redacted(hass: HomeAssistant, entry, freezer) -> None:
    """No tracker id or coordinates in diagnostics."""
    await charge(hass, freezer)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = str(diag)
    for real_id in (TRACKER, POWER, STATUS, SOC, "zone.office"):
        assert real_id not in text
    # B3: every subentry title and name field is redacted (place names).
    assert {s["title"] for s in diag["subentries"]} == {"**REDACTED**"}
    assert "Office" not in text
    assert "latitude" not in text or "**REDACTED**" in text
    assert diag["sessions_count"] == 1


async def test_blip_and_discard_keep_last_reset(hass: HomeAssistant, entry, freezer) -> None:
    """A pending blip and a discarded session never move last_reset back or lower totals."""
    totals: list[float] = []

    def check() -> str:
        totals.append(float(_state(hass, "total_energy").state))
        assert totals == sorted(totals), totals
        return _state(hass, "session_energy").attributes["last_reset"]

    await charge(hass, freezer)
    first = check()

    # Blip: indication for less than the 60 s confirm, then lost.
    set_car(hass, power=7000, status="Charging", soc=60)
    await hass.async_block_till_done()
    assert check() == first
    set_car(hass, power=0, status="Complete", soc=60)
    await hass.async_block_till_done()
    await advance(hass, freezer, 2)
    assert check() == first

    # Confirmed session below min_session_kwh (3 kW x 2 min = 0.1 kWh) -> DISCARDED.
    set_car(hass, power=3000, status="Charging", soc=60)
    await hass.async_block_till_done()
    await advance(hass, freezer, 2)
    started = check()
    assert started > first
    set_car(hass, power=0, status="Complete", soc=60)
    await hass.async_block_till_done()
    await advance(hass, freezer, 20)
    assert len(entry.runtime_data.store.sessions) == 1
    assert check() == started

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert check() == started


async def test_price_entity_flags_price_at_end(hass: HomeAssistant, entry, freezer) -> None:
    """Tariff with a price entity: price read at the end, session flagged price_at_end."""
    hass.states.async_set("sensor.price", "0.20")
    hass.config_entries.async_update_subentry(
        entry, entry.subentries[TARIFF_ID], data={"price_entity": "sensor.price"}
    )
    await hass.async_block_till_done()
    await charge(hass, freezer)
    session = entry.runtime_data.store.sessions[0].session
    assert "price_at_end" in session.flags
    assert abs(float(session.cost.total) - 0.20 * float(session.energy_kwh)) < 0.01


async def test_location_resolved_late_and_saved_at_once(
    hass: HomeAssistant, hass_storage, entry, freezer
) -> None:
    """B1: no tracker state at confirm -> location resolved when it comes; start/end saved now."""
    key = f"{DOMAIN}.{entry.entry_id}"
    vehicle = entry.runtime_data.vehicles[VEHICLE_ID]
    set_car(hass, power=7000, status="Charging", soc=50)
    hass.states.async_remove(TRACKER)
    await hass.async_block_till_done()
    while vehicle.detector.phase is not Phase.CHARGING:
        await advance(hass, freezer, 1)
    # Saved at once (no 10 s debounce): an unclean stop now keeps the session.
    assert hass_storage[key]["data"]["detectors"][VEHICLE_ID]["phase"] == "charging"
    assert vehicle.location_id == LOCATION_UNKNOWN
    reset = _state(hass, "session_energy").attributes["last_reset"]

    hass.states.async_set(TRACKER, "not_home", {**OFFICE, "gps_accuracy": 5})
    await advance(hass, freezer, 1)
    assert vehicle.location_id == LOCATION_ID
    assert _state(hass, "session_energy").attributes["last_reset"] == reset

    hass.states.async_set(POWER, "0", {"unit_of_measurement": "W"})
    hass.states.async_set(STATUS, "Complete")
    while not entry.runtime_data.store.sessions:
        await advance(hass, freezer, 1)
    assert entry.runtime_data.store.sessions[0].session.location_id == LOCATION_ID
    assert len(hass_storage[key]["data"]["sessions"]) == 1
    assert _state(hass, "session_energy").attributes["last_reset"] == reset


async def test_remove_entry_removes_store(
    hass: HomeAssistant, hass_storage, entry, freezer
) -> None:
    """B4: removing the entry deletes its Store file."""
    await charge(hass, freezer)
    await hass.config_entries.async_unload(entry.entry_id)
    key = f"{DOMAIN}.{entry.entry_id}"
    assert key in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage


async def test_session_energy_and_cost_rounded(hass: HomeAssistant, entry, freezer) -> None:
    """13 min at 7 kW: 1.5166... kWh; the states have 2 decimals, not the raw Decimal."""
    await charge(hass, freezer, minutes=13)
    for key in ("session_energy", "session_cost"):
        state = _state(hass, key).state
        assert len(state.partition(".")[2]) <= 2, (key, state)
    assert float(_state(hass, "session_energy").state) == pytest.approx(1.52, abs=0.02)
