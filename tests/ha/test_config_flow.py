"""Config flow and subentry flows."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import async_mock_service

from custom_components.ev_charge_monitor.const import DOMAIN

from .conftest import LOCATION_ID, POWER, TARIFF_ID, VEHICLE_ID
from .test_vehicle_values import _step1


async def test_user_flow_single_entry(hass: HomeAssistant) -> None:
    """Create the entry; a second one aborts."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_add_tariff_location_vehicle(hass: HomeAssistant, entry) -> None:
    """Add subentries; the new vehicle gets entities after the reload."""
    flow = hass.config_entries.subentries
    result = await flow.async_init((entry.entry_id, "tariff"), context={"source": SOURCE_USER})
    result = await flow.async_configure(
        result["flow_id"], {"name": "Home", "price_per_kwh": 0.12, "price_entity": "sensor.p"}
    )
    assert result["errors"] == {"base": "price_one_of"}
    result = await flow.async_configure(result["flow_id"], {"name": "Home", "price_per_kwh": 0.12})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    result = await flow.async_init((entry.entry_id, "vehicle"), context={"source": SOURCE_USER})
    result = await flow.async_configure(
        result["flow_id"], {"name": "Second car", "power_entity": POWER, "advanced": {}}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert len(entry.runtime_data.vehicles) == 2


async def test_add_meter_location(hass: HomeAssistant, entry) -> None:
    """A location with its own meter: phone list from notify.mobile_app_*, meter runtime."""
    async_mock_service(hass, "notify", "mobile_app_phone")
    flow = hass.config_entries.subentries
    result = await flow.async_init((entry.entry_id, "location"), context={"source": SOURCE_USER})
    schema = result["data_schema"].schema["meter"].schema.schema
    notify = next(v for k, v in schema.items() if k == "notify_target")
    assert notify.config["options"] == ["mobile_app_phone"]
    result = await flow.async_configure(
        result["flow_id"],
        {
            "name": "Garage",
            "zone": "zone.home",
            "tariff": TARIFF_ID,
            "meter_mode": "manual",
            "meter": {"meter_decimals": 1, "notify_target": "mobile_app_phone"},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    meter = next(iter(entry.runtime_data.meters.values()))
    assert (meter.name, meter.notify_target) == ("Garage", "mobile_app_phone")


async def test_meter_location_notify_target_gone(hass: HomeAssistant, entry) -> None:
    """Finding 13: a notify target that no longer exists is refused."""
    async_mock_service(hass, "notify", "mobile_app_phone")
    flow = hass.config_entries.subentries
    result = await flow.async_init((entry.entry_id, "location"), context={"source": SOURCE_USER})
    hass.services.async_remove("notify", "mobile_app_phone")
    result = await flow.async_configure(
        result["flow_id"],
        {
            "name": "Garage",
            "zone": "zone.home",
            "tariff": TARIFF_ID,
            "meter_mode": "manual",
            "meter": {"notify_target": "mobile_app_phone"},
        },
    )
    assert result["errors"] == {"base": "notify_target_unknown"}


async def test_reconfigure_vehicle(hass: HomeAssistant, entry) -> None:
    """Reconfigure keeps the subentry id and reloads the entry."""
    subentry = entry.subentries[VEHICLE_ID]
    result = await entry.start_subentry_reconfigure_flow(hass, VEHICLE_ID)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Renamed", **_step1(subentry.data)}
    )
    assert result["step_id"] == "values"  # a status entity is set
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.subentries[VEHICLE_ID].title == "Renamed"
    assert entry.runtime_data.vehicles[VEHICLE_ID].name == "Renamed"


async def test_location_needs_tariff(hass: HomeAssistant) -> None:
    """A location cannot be added before a tariff."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    entry_id = result["result"].entry_id
    await hass.async_block_till_done()
    result = await hass.config_entries.subentries.async_init(
        (entry_id, "location"), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_tariff"


async def test_start_confirm_wired(hass: HomeAssistant, entry) -> None:
    """Q6: "Start after charging for" reaches the detector; default stays 60 s."""
    vehicle = entry.runtime_data.vehicles[VEHICLE_ID]
    assert vehicle.detector.config.start_confirm == timedelta(seconds=60)
    sub = entry.subentries[VEHICLE_ID]
    result = await entry.start_subentry_reconfigure_flow(hass, VEHICLE_ID)
    advanced = sub.data.get("advanced", {}) | {"start_confirm_min": 6, "end_after_min": 6}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": sub.title, **_step1(sub.data), "advanced": advanced}
    )
    await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    config = entry.runtime_data.vehicles[VEHICLE_ID].detector.config
    assert (config.start_confirm, config.end_after) == (timedelta(minutes=6),) * 2


async def test_reconfigure_location_prefills_below_pct(hass: HomeAssistant, entry) -> None:
    """A location saved before the "below" option: the form shows 0 %, its default."""
    assert "meter" not in entry.subentries[LOCATION_ID].data
    result = await entry.start_subentry_reconfigure_flow(hass, LOCATION_ID)
    meter = next(k for k in result["data_schema"].schema if k == "meter")
    fields = result["data_schema"].schema[meter].schema.schema
    below = next(k for k in fields if k == "check_below_pct")
    assert below.description == {"suggested_value": 0}
