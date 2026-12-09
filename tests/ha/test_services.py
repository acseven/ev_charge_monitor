"""get_sessions action."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr

from custom_components.ev_charge_monitor.const import DOMAIN

from .conftest import AWAY, VEHICLE_ID, charge


async def _call(hass: HomeAssistant, **data):
    return await hass.services.async_call(
        DOMAIN, "get_sessions", data, blocking=True, return_response=True
    )


async def test_get_sessions_filters(hass: HomeAssistant, entry, freezer) -> None:
    """Filter by vehicle and location; totals add up."""
    await charge(hass, freezer)
    await charge(hass, freezer, where=AWAY)
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, VEHICLE_ID), entry.entry_id)

    everything = await _call(hass, config_entry_id=entry.entry_id, vehicle=device.id)
    assert everything["totals"]["sessions"] == 2
    row = everything["sessions"][0]
    assert row["location"] == "Office"
    assert row["currency"] == hass.config.currency
    assert set(row) >= {"start", "end", "energy_kwh", "soc_start", "soc_end", "cost", "gaps_min"}
    assert row["meter"] is None  # no meter at this location

    office = await _call(hass, config_entry_id=entry.entry_id, location=["office"])
    assert office["totals"]["sessions"] == 1
    other = await _call(hass, config_entry_id=entry.entry_id, location="other", limit=5)
    assert other["sessions"][0]["location_id"] == "other"
    total = everything["totals"]["energy_kwh"]
    assert total == pytest.approx(
        office["totals"]["energy_kwh"] + other["totals"]["energy_kwh"], abs=0.002
    )


async def test_get_sessions_errors(hass: HomeAssistant, entry) -> None:
    """Bad entry, location or date range raise validation errors."""
    with pytest.raises(ServiceValidationError):
        await _call(hass, config_entry_id="nope")
    with pytest.raises(ServiceValidationError):
        await _call(hass, config_entry_id=entry.entry_id, location=["mars"])
    with pytest.raises(ServiceValidationError):
        await _call(hass, config_entry_id=entry.entry_id, start="2026-11-10", end="2026-11-01")
