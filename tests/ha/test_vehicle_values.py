"""Vehicle flow, step "values": the status and plug values, picked from the entity's states."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import selector as sel

from .conftest import POWER, STATUS, VEHICLE_ID, step1
from .conftest import VALUE_LISTS as LISTS

PLUG = "binary_sensor.x"


def _fields(result) -> dict[str, tuple[Any, Any]]:
    """Field -> (selector, suggested value) of a shown form."""
    return {
        str(key): (selector, (key.description or {}).get("suggested_value"))
        for key, selector in result["data_schema"].schema.items()
    }


def _options(selector) -> list[str]:
    assert isinstance(selector, sel.SelectSelector)
    assert selector.config["multiple"]
    assert selector.config["custom_value"]
    return [o["value"] if isinstance(o, dict) else o for o in selector.config["options"]]


async def _add(hass: HomeAssistant, entry, **step1):
    flow = hass.config_entries.subentries
    result = await flow.async_init((entry.entry_id, "vehicle"), context={"source": SOURCE_USER})
    return await flow.async_configure(
        result["flow_id"], {"name": "Second car", "power_entity": POWER, "advanced": {}, **step1}
    )


async def test_enum_status_and_binary_plug(hass: HomeAssistant, entry) -> None:
    """Enum sensor: its options; binary_sensor: on/off, pre-selected; defaults are offered."""
    hass.states.async_set("sensor.example_status", "idle", {"options": ["idle", "charging"]})
    hass.states.async_set(PLUG, "on")
    result = await _add(hass, entry, status_entity="sensor.example_status", plug_entity=PLUG)
    assert result["step_id"] == "values"
    fields = _fields(result)
    assert set(fields) == set(LISTS)
    assert _options(fields["charging_values"][0]) == ["idle", "charging"]  # no "Charging" twice
    assert _options(fields["plug_connected_values"][0]) == ["on", "off", "Connected"]
    assert _options(fields["plug_disconnected_values"][0]) == ["on", "off", "Disconnected"]
    assert fields["charging_values"][1] == ["Charging"]
    assert fields["plug_connected_values"][1] == ["on"]  # not "Connected": never matches
    assert fields["plug_disconnected_values"][1] == ["off"]

    flow = hass.config_entries.subentries
    result = await flow.async_configure(
        result["flow_id"],
        {
            "charging_values": ["charging"],
            "plug_connected_values": ["on"],
            "plug_disconnected_values": ["off"],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert (data["charging_values"], data["plug_connected_values"]) == (["charging"], ["on"])
    assert data["plug_disconnected_values"] == ["off"]
    await hass.async_block_till_done()
    assert len(entry.runtime_data.vehicles) == 2


async def test_status_only_free_text(hass: HomeAssistant, entry) -> None:
    """A sensor without options: free text; no plug entity: no plug lists in the step."""
    hass.states.async_set("sensor.x", "Idle")
    result = await _add(hass, entry, status_entity="sensor.x")
    fields = _fields(result)
    assert list(fields) == ["charging_values"]
    assert isinstance(fields["charging_values"][0], sel.TextSelector)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"charging_values": ["Busy"]}
    )
    data = result["data"]
    assert data["charging_values"] == ["Busy"]
    assert data["plug_connected_values"] == ["Connected"]  # plug lists keep the defaults


async def test_cleared_list_uses_default(hass: HomeAssistant, entry) -> None:
    """A list cleared in the step is not saved: the runtime uses the default."""
    hass.states.async_set("sensor.x", "Idle")
    result = await _add(hass, entry, status_entity="sensor.x")
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert "charging_values" not in result["data"]


async def test_no_entities_no_second_step(hass: HomeAssistant, entry) -> None:
    result = await _add(hass, entry)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert [data[k] for k in LISTS] == [["Charging"], ["Connected"], ["Disconnected"]]


async def test_reconfigure_saved_value_outside_options(hass: HomeAssistant, entry) -> None:
    """A saved value the entity does not list still shows and is kept."""
    hass.states.async_set(STATUS, "idle", {"options": ["idle", "charging"]})
    sub = entry.subentries[VEHICLE_ID]
    data = {**sub.data, "charging_values": ["Busy"]}  # typed before; not an entity option
    hass.config_entries.async_update_subentry(entry, sub, data=data)
    await hass.async_block_till_done()
    flow = hass.config_entries.subentries
    result = await entry.start_subentry_reconfigure_flow(hass, VEHICLE_ID)
    assert not set(LISTS) & set(_fields(result))  # step 1 has no value lists
    result = await flow.async_configure(result["flow_id"], {"name": sub.title, **step1(sub.data)})
    selector, suggested = _fields(result)["charging_values"]
    assert _options(selector) == ["idle", "charging", "Busy"]
    assert suggested == ["Busy"]  # the saved list, not the default
    result = await flow.async_configure(result["flow_id"], {"charging_values": suggested})
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries[VEHICLE_ID].data["charging_values"] == ["Busy"]


async def test_reconfigure_keeps_lists_of_unset_entity(hass: HomeAssistant, entry) -> None:
    """Status entity removed: no second step, and the saved lists stay as they are."""
    sub = entry.subentries[VEHICLE_ID]
    result = await entry.start_subentry_reconfigure_flow(hass, VEHICLE_ID)
    first = {k: v for k, v in step1(sub.data).items() if k != "status_entity"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": sub.title, **first}
    )
    assert result["reason"] == "reconfigure_successful"
    data = entry.subentries[VEHICLE_ID].data
    assert "status_entity" not in data
    assert data["charging_values"] == ["Charging"]
    assert data["plug_connected_values"] == ["Connected"]  # not saved before: the default


async def test_reconfigure_binary_keeps_saved_values(hass: HomeAssistant, entry) -> None:
    """binary_sensor with saved lists: those are pre-selected, as saved, in any case."""
    hass.states.async_set(PLUG, "on")
    hass.states.async_set(STATUS, "idle", {"options": ["idle", "charging"]})
    sub = entry.subentries[VEHICLE_ID]
    saved = {"plug_connected_values": ["Connected"], "charging_values": ["CHARGING"]}
    data = {**sub.data, "plug_entity": PLUG, **saved}
    hass.config_entries.async_update_subentry(entry, sub, data=data)
    await hass.async_block_till_done()
    flow = hass.config_entries.subentries
    result = await entry.start_subentry_reconfigure_flow(hass, VEHICLE_ID)
    result = await flow.async_configure(result["flow_id"], {"name": sub.title, **step1(data)})
    fields = _fields(result)
    assert fields["plug_connected_values"][1] == ["Connected"]  # saved: not replaced by on
    assert fields["plug_disconnected_values"][1] == ["off"]  # not saved: binary default
    assert _options(fields["charging_values"][0]) == ["idle", "charging", "CHARGING"]
    assert fields["charging_values"][1] == ["CHARGING"]
