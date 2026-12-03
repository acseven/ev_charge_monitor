"""Charge ETA sensor and charge alerts (plan 01, slice 3)."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_mock_service

from custom_components.ev_charge_monitor.const import DOMAIN

from .conftest import AWAY, POWER, VEHICLE_DATA, VEHICLE_ID, advance, make_entry, set_car

PLUG = "sensor.car_plug"
TIME_TO_FULL = "sensor.car_time_to_full"
PHONE = "mobile_app_phone"


async def _setup(hass: HomeAssistant, **alerts):
    calls = async_mock_service(hass, "notify", PHONE)
    set_car(hass, power=0, status="Idle", soc=50, where=AWAY)
    hass.states.async_set(PLUG, "Connected")
    data = VEHICLE_DATA | {
        "plug_entity": PLUG,
        "alerts": {"notify_target": PHONE, "time_to_full_entity": TIME_TO_FULL, **alerts},
    }
    entry = make_entry(data)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, calls


def _eta(hass: HomeAssistant) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{VEHICLE_ID}_charge_eta")
    return hass.states.get(entity_id).state


def _titles(calls) -> list[str]:
    return [c.data["title"] for c in calls]


async def test_eta_from_power_and_from_the_car(hass: HomeAssistant, zone, freezer) -> None:
    """No car time: (100 − 50) % of 79 kWh at 7 kW × 0.95; with it, the car's minutes."""
    await _setup(hass)
    assert _eta(hass) == "unknown"
    set_car(hass, power=7000, status="Charging", soc=50, where=AWAY)
    await advance(hass, freezer, 2)
    eta = dt_util.parse_datetime(_eta(hass))
    expected = dt_util.utcnow() + timedelta(hours=39.5 / 6.65)
    assert abs((eta - expected).total_seconds()) < 120

    hass.states.async_set(TIME_TO_FULL, "1.5", {"unit_of_measurement": "h"})
    await advance(hass, freezer, 1)
    eta = dt_util.parse_datetime(_eta(hass))
    assert abs((eta - dt_util.utcnow() - timedelta(minutes=90)).total_seconds()) < 120

    set_car(hass, power=0, status="Complete", soc=60, where=AWAY)
    await advance(hass, freezer, 4)  # stopped after end_after (3 min)
    assert _eta(hass) == "unknown"


async def test_minutes_before_and_target_once(hass: HomeAssistant, zone, freezer) -> None:
    """Alert X min before the ETA, then at the target; each once per session."""
    _, calls = await _setup(hass, target_soc=80, alert_minutes=15)
    hass.states.async_set(TIME_TO_FULL, "20", {"unit_of_measurement": "min"})
    set_car(hass, power=7000, status="Charging", soc=70, where=AWAY)
    await advance(hass, freezer, 2)
    assert calls == []
    hass.states.async_set(TIME_TO_FULL, "14", {"unit_of_measurement": "min"})
    await advance(hass, freezer, 3)
    assert _titles(calls) == ["Charge almost done"]
    assert calls[0].data["message"] == "Car: about 14 min left."
    assert calls[0].data["data"]["tag"] == f"evcm_{VEHICLE_ID}_charge"

    set_car(hass, power=7000, status="Charging", soc=80, where=AWAY)
    await advance(hass, freezer, 3)
    assert _titles(calls) == ["Charge almost done", "Target reached"]


async def test_stopped_early_and_cable(hass: HomeAssistant, zone, freezer) -> None:
    """Stop below the target with the plug in: early-stop alert; 15 min on, the cable alert."""
    entry, calls = await _setup(hass, target_soc=80, cable_after_min=15)
    set_car(hass, power=7000, status="Charging", soc=50, where=AWAY)
    await advance(hass, freezer, 10)
    set_car(hass, power=0, status="Complete", soc=55, where=AWAY)
    await advance(hass, freezer, 2)
    assert calls == []  # a stop shorter than end_after is not a stop yet
    await advance(hass, freezer, 2)
    assert _titles(calls) == ["Charging stopped"]
    assert "55 %" in calls[0].data["message"]

    await advance(hass, freezer, 12)  # the session ends at stop + merge gap (15 min)
    assert len(entry.runtime_data.store.sessions) == 1
    assert _titles(calls) == ["Charging stopped", "Cable still connected"]
    await advance(hass, freezer, 30)
    assert len(calls) == 2


async def test_no_cable_alert_at_own_location(hass: HomeAssistant, zone, freezer) -> None:
    """At a configured location the cable alert is off (public chargers only)."""
    _, calls = await _setup(hass, cable_after_min=15)
    set_car(hass, power=7000, status="Charging", soc=50)
    await advance(hass, freezer, 10)
    set_car(hass, power=0, status="Complete", soc=55)
    await advance(hass, freezer, 40)
    assert calls == []  # no target: no early-stop alert either


async def test_flow_refuses_unknown_phone(hass: HomeAssistant, entry) -> None:
    """A phone that is gone since the form was shown is refused; a known one is saved."""
    async_mock_service(hass, "notify", PHONE)
    flow = hass.config_entries.subentries
    result = await flow.async_init((entry.entry_id, "vehicle"), context={"source": SOURCE_USER})
    hass.services.async_remove("notify", PHONE)
    data = {"name": "Second car", "power_entity": POWER, "advanced": {}}
    result = await flow.async_configure(
        result["flow_id"], data | {"alerts": {"notify_target": PHONE}}
    )
    assert result["errors"] == {"base": "notify_target_unknown"}
    async_mock_service(hass, "notify", PHONE)
    result = await flow.async_init((entry.entry_id, "vehicle"), context={"source": SOURCE_USER})
    result = await flow.async_configure(
        result["flow_id"], data | {"alerts": {"notify_target": PHONE, "target_soc": 80}}
    )
    await hass.async_block_till_done()
    vehicle = next(v for v in entry.runtime_data.vehicles.values() if v.name == "Second car")
    assert (vehicle.alerts.notify_target, vehicle.alerts.target_soc) == (PHONE, 80)
