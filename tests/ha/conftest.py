"""Fixtures for HA-layer tests. Generic ids only (privacy rule P4)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.ev_charge_monitor.const import DOMAIN

VEHICLE_ID = "vehicle1"
LOCATION_ID = "location1"
TARIFF_ID = "tariff1"

POWER = "sensor.car_power"
STATUS = "sensor.car_status"
SOC = "sensor.car_soc"
TRACKER = "device_tracker.car"
OFFICE = {"latitude": 10, "longitude": 20}  # test zone, not a real place
AWAY = {"latitude": -10, "longitude": -20}

VEHICLE_DATA = {
    "power_entity": POWER,
    "status_entity": STATUS,
    "charging_values": ["Charging"],
    "soc_entity": SOC,
    "tracker_entity": TRACKER,
    "usable_capacity_kwh": 79,
    "advanced": {},
}


VALUE_LISTS = ("charging_values", "plug_connected_values", "plug_disconnected_values")


def step1(data: dict) -> dict:
    """Stored vehicle data without the value lists: the input of the vehicle flow's first step."""
    return {k: v for k, v in data.items() if k not in VALUE_LISTS}


def make_entry(vehicle_data: dict = VEHICLE_DATA) -> MockConfigEntry:
    """Entry with one tariff, one location (zone.office) and one vehicle."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="EV Charge and Monitoring",
        data={},
        options={"other_price_per_kwh": 0.45},
        subentries_data=[
            ConfigSubentryData(
                subentry_id=TARIFF_ID,
                subentry_type="tariff",
                title="Office tariff",
                data={"price_per_kwh": 0.16},
                unique_id=None,
            ),
            ConfigSubentryData(
                subentry_id=LOCATION_ID,
                subentry_type="location",
                title="Office",
                data={"zone": "zone.office", "tariff": TARIFF_ID},
                unique_id=None,
            ),
            ConfigSubentryData(
                subentry_id=VEHICLE_ID,
                subentry_type="vehicle",
                title="Car",
                data=vehicle_data,
                unique_id=None,
            ),
        ],
    )


def set_car(hass: HomeAssistant, *, power: float, status: str, soc: float, where=OFFICE) -> None:
    """Set the car entities."""
    hass.states.async_set(POWER, str(power), {"unit_of_measurement": "W"})
    hass.states.async_set(STATUS, status)
    hass.states.async_set(SOC, str(soc), {"unit_of_measurement": "%"})
    if where is None:
        hass.states.async_set(TRACKER, "unavailable")
    else:
        hass.states.async_set(TRACKER, "not_home", {**where, "gps_accuracy": 5})


async def advance(hass: HomeAssistant, freezer, minutes: int) -> None:
    """Move time on, one minute at a time (the runtime ticks every 60 s)."""
    for _ in range(minutes):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


@pytest.fixture(autouse=True)
def _recorder(recorder_mock) -> None:
    """The recorder is a dependency of the integration (plan 02, slice 5): every HA test has it."""


@pytest.fixture
async def zone(hass: HomeAssistant) -> None:
    """zone.office around OFFICE."""
    assert await async_setup_component(
        hass, "zone", {"zone": [{"name": "Office", **OFFICE, "radius": 100}]}
    )


@pytest.fixture
async def entry(hass: HomeAssistant, zone) -> MockConfigEntry:
    """Loaded entry, car idle at the office."""
    set_car(hass, power=0, status="Idle", soc=50)
    entry = make_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def charge(hass: HomeAssistant, freezer, *, where=OFFICE, minutes: int = 60) -> None:
    """One 7 kW session of ``minutes``, then wait until it ends (end + merge gap)."""
    set_car(hass, power=7000, status="Charging", soc=50, where=where)
    await hass.async_block_till_done()
    await advance(hass, freezer, minutes)
    set_car(hass, power=0, status="Complete", soc=60, where=where)
    await hass.async_block_till_done()
    await advance(hass, freezer, 20)
