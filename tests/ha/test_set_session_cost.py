"""set_session_cost and the last-session cost number: cost only, totals recompute."""

from __future__ import annotations

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.ev_charge_monitor.const import DOMAIN

from .conftest import VEHICLE_ID, charge, make_entry
from .test_add_session import _add, _month, _setup, _totals


async def _set(hass: HomeAssistant, entry, sid: str, cost):
    return await hass.services.async_call(
        DOMAIN,
        "set_session_cost",
        {"config_entry_id": entry.entry_id, "session_id": sid, "cost": cost},
        blocking=True,
        return_response=True,
    )


def _number(hass: HomeAssistant) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{VEHICLE_ID}_last_session_cost"
    )
    assert entity_id
    return entity_id


async def test_past_session_totals_recompute(hass: HomeAssistant, zone, freezer) -> None:
    """A past (manual) session: only its cost changes; totals and month follow."""
    entry = make_entry()
    vehicle = await _setup(hass, freezer, entry)
    await charge(hass, freezer)
    added = (await _add(hass, entry, vehicle, 30, location="Office"))["session"]
    await hass.async_block_till_done()
    vehicle_before, month_before = _totals(hass), _month(hass)
    old = added["cost"]

    row = (await _set(hass, entry, added["session_id"], 5.5))["session"]
    await hass.async_block_till_done()
    assert row["cost"] == 5.5
    assert (row["energy_kwh"], row["start"], row["location_id"]) == (
        added["energy_kwh"],
        added["start"],
        added["location_id"],
    )
    delta = 5.5 - old
    assert _totals(hass)[1] == pytest.approx(vehicle_before[1] + delta)
    assert _month(hass)[1] == pytest.approx(month_before[1] + delta)
    assert _totals(hass)[0] == pytest.approx(vehicle_before[0])  # energy unchanged
    sessions = entry.runtime_data.store.sessions
    assert "cost_corrected" in next(
        r for r in sessions if r.session.session_id == added["session_id"]
    ).session.flags


async def test_last_session_number(hass: HomeAssistant, zone, freezer) -> None:
    """The number shows the last session cost; setting it overwrites that session only."""
    entry = make_entry()
    await _setup(hass, freezer, entry)
    await charge(hass, freezer)
    store = entry.runtime_data.store
    (rec,) = store.sessions
    entity_id = _number(hass)
    assert float(hass.states.get(entity_id).state) == pytest.approx(float(rec.session.cost.total))

    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity_id, "value": 3.21}, blocking=True
    )
    await hass.async_block_till_done()
    assert float(rec.session.cost.total) == pytest.approx(3.21)
    assert float(hass.states.get(entity_id).state) == pytest.approx(3.21)
    assert _totals(hass)[1] == pytest.approx(3.21)

    with pytest.raises(ServiceValidationError):  # negative: refused by the entity range
        await hass.services.async_call(
            "number", "set_value", {"entity_id": entity_id, "value": -1}, blocking=True
        )
    assert float(rec.session.cost.total) == pytest.approx(3.21)


async def test_unknown_id_and_negative(hass: HomeAssistant, zone, freezer) -> None:
    """Unknown id and a negative cost are errors; nothing changes."""
    entry = make_entry()
    vehicle = await _setup(hass, freezer, entry)
    added = (await _add(hass, entry, vehicle, 30, location="Office"))["session"]
    before = _totals(hass)
    with pytest.raises(ServiceValidationError):
        await _set(hass, entry, "nope", 1)
    with pytest.raises(vol.Invalid):
        await _set(hass, entry, added["session_id"], -0.01)
    assert _totals(hass) == before
