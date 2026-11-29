"""add_session (plan 02, slice 2): manual past sessions; only the totals move."""

from __future__ import annotations

from datetime import timedelta

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.ev_charge_monitor.const import DOMAIN
from custom_components.ev_charge_monitor.engine.models import Session
from custom_components.ev_charge_monitor.store import StoredSession

from .conftest import LOCATION_ID, VEHICLE_ID, advance, charge, make_entry, set_car
from .test_meter import meter_entry


async def _setup(hass: HomeAssistant, freezer, entry) -> str:
    freezer.move_to("2026-11-20 12:00:00+00:00")
    set_car(hass, power=0, status="Idle", soc=50)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, VEHICLE_ID), entry.entry_id)
    assert device
    return device.id


async def _add(hass: HomeAssistant, entry, vehicle: str, hours_ago: float, **data):
    start = dt_util.utcnow() - timedelta(hours=hours_ago)
    data = {
        "config_entry_id": entry.entry_id,
        "vehicle": vehicle,
        "start": start,
        "end": start + timedelta(hours=1),
        "energy_kwh": 20,
    } | data
    return await hass.services.async_call(
        DOMAIN, "add_session", data, blocking=True, return_response=True
    )


MONTH_KEYS = ("location_month_energy", "location_month_cost", "location_month_sessions")
VEHICLE_KEYS = ("total_energy", "total_cost", "month_energy", "month_cost")


def _snapshot(hass: HomeAssistant) -> dict:
    """State and attributes (last_reset too) of every entity of the integration.

    Except the location and vehicle totals: they count all sessions (see ``_month``, ``_totals``).
    """
    registry = er.async_get(hass)
    month = {f"{LOCATION_ID}_{k}" for k in MONTH_KEYS} | {f"{VEHICLE_ID}_{k}" for k in VEHICLE_KEYS}
    return {
        e.entity_id: (s.state, dict(s.attributes))
        for e in registry.entities.values()
        if e.platform == DOMAIN
        and e.unique_id not in month
        and (s := hass.states.get(e.entity_id))
    }


def _month(hass: HomeAssistant) -> tuple[float, float, int]:
    """(energy, cost, sessions) of the location this month."""
    registry = er.async_get(hass)
    values = []
    for key in MONTH_KEYS:
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{LOCATION_ID}_{key}")
        assert entity_id, key
        values.append(float(hass.states.get(entity_id).state))
    return values[0], values[1], int(values[2])


def _totals(hass: HomeAssistant) -> tuple[float, ...]:
    """Vehicle (total energy, total cost, month energy, month cost)."""
    registry = er.async_get(hass)
    ids = [
        registry.async_get_entity_id("sensor", DOMAIN, f"{VEHICLE_ID}_{k}") for k in VEHICLE_KEYS
    ]
    assert all(ids), ids
    return tuple(float(hass.states.get(i).state) for i in ids)


async def test_add_session_stored_and_sensors_still(hass: HomeAssistant, zone, freezer) -> None:
    """Flags imported + manual, today's price, no_soc; no entity changes; get_sessions shows it."""
    entry = make_entry()
    vehicle = await _setup(hass, freezer, entry)
    await charge(hass, freezer)
    before, (kwh, cost, count) = _snapshot(hass), _month(hass)
    vehicle_kwh, vehicle_cost, *_ = _totals(hass)

    result = await _add(hass, entry, vehicle, 30, location="Office")
    await hass.async_block_till_done()  # no car sample: the action itself refreshes
    assert _month(hass) == pytest.approx((kwh + 20, cost + 20 * 0.16, count + 1))
    added = (vehicle_kwh + 20, vehicle_cost + 20 * 0.16)
    assert _totals(hass) == pytest.approx(added * 2)  # total and month: same session
    await advance(hass, freezer, 2)

    s = result["session"]
    assert s["source"] == "manual"
    assert set(s["flags"]) >= {"imported", "manual", "price_today", "no_soc"}
    assert s["location_id"] == LOCATION_ID
    assert s["cost"] == pytest.approx(20 * 0.16)
    assert s["energy_source"] == "manual"
    assert _snapshot(hass) == before
    rec = entry.runtime_data.store.session(s["session_id"])
    assert rec is not None
    assert rec.price_per_kwh is not None

    rows = await hass.services.async_call(
        DOMAIN,
        "get_sessions",
        {"config_entry_id": entry.entry_id},
        blocking=True,
        return_response=True,
    )
    assert [r["source"] for r in rows["sessions"]] == ["manual", "live"]
    live = await hass.services.async_call(
        DOMAIN,
        "get_sessions",
        {"config_entry_id": entry.entry_id, "include_imported": False},
        blocking=True,
        return_response=True,
    )
    assert [r["source"] for r in live["sessions"]] == ["live"]


async def test_add_session_locations(hass: HomeAssistant, zone, freezer) -> None:
    """Zone of today, other, unknown (default); SoC given: no no_soc flag."""
    entry = make_entry()
    vehicle = await _setup(hass, freezer, entry)
    by_zone = await _add(hass, entry, vehicle, 10, location="zone.office", soc_start=20, soc_end=60)
    assert by_zone["session"]["location_id"] == LOCATION_ID
    assert "no_soc" not in by_zone["session"]["flags"]
    other = await _add(hass, entry, vehicle, 20, location="other")
    assert other["session"]["cost"] == pytest.approx(20 * 0.45)
    unknown = await _add(hass, entry, vehicle, 30)
    assert unknown["session"]["location_id"] == "unknown"
    assert unknown["session"]["cost"] is None
    assert "price_today" not in unknown["session"]["flags"]


async def test_add_session_errors(hass: HomeAssistant, zone, freezer) -> None:
    """Overlap (stored or live), bad times, bad energy: refused, nothing stored."""
    entry = make_entry()
    vehicle = await _setup(hass, freezer, entry)
    await _add(hass, entry, vehicle, 10)
    store = entry.runtime_data.store
    cases = [
        ({"hours_ago": 9.5}, "session_overlap"),
        ({"hours_ago": 5, "end": dt_util.utcnow() - timedelta(hours=6)}, "end_before_start"),
        ({"hours_ago": 0.5}, "session_in_future"),
        ({"hours_ago": 5, "location": "mars"}, "unknown_location"),
        ({"hours_ago": 5, "vehicle": "nope"}, "unknown_vehicle"),
    ]
    for data, key in cases:
        data = {"vehicle": vehicle} | data
        hours = data.pop("hours_ago")
        vid = data.pop("vehicle")
        with pytest.raises(ServiceValidationError) as err:
            await _add(hass, entry, vid, hours, **data)
        assert err.value.translation_key == key
    with pytest.raises(vol.Invalid):
        await _add(hass, entry, vehicle, 5, energy_kwh=0)
    with pytest.raises(vol.Invalid):
        await _add(hass, entry, vehicle, 5, soc_start=120)

    set_car(hass, power=7000, status="Charging", soc=50)
    await advance(hass, freezer, 10)
    with pytest.raises(ServiceValidationError) as err:
        await _add(hass, entry, vehicle, 1)  # 1 h ago .. now: overlaps the live session
    assert err.value.translation_key == "session_overlap"
    assert len(store.sessions) == 1


async def test_add_session_meter_location_still(hass: HomeAssistant, zone, freezer) -> None:
    """At a meter location: no notification, meter sensors and to_complete do not change."""
    calls = []
    hass.services.async_register("notify", "mobile_app_phone", calls.append)
    entry = meter_entry(notify_target="mobile_app_phone")
    vehicle = await _setup(hass, freezer, entry)
    before = _snapshot(hass)
    await _add(hass, entry, vehicle, 3, location="Office")
    await advance(hass, freezer, 2)
    assert _snapshot(hass) == before  # meter sensors too: no readings
    assert _month(hass)[0] == pytest.approx(20)
    assert not calls


async def test_add_session_review_nits(hass: HomeAssistant, zone, freezer) -> None:
    """PR #8 nits: energy below 0.001, SoC decrease, zero-length stored session, touching."""
    entry = make_entry()
    vehicle = await _setup(hass, freezer, entry)
    store = entry.runtime_data.store
    with pytest.raises(vol.Invalid):
        await _add(hass, entry, vehicle, 5, energy_kwh=0.0001)
    await _add(hass, entry, vehicle, 5, energy_kwh=0.001)
    with pytest.raises(ServiceValidationError) as err:
        await _add(hass, entry, vehicle, 10, soc_start=60, soc_end=40)
    assert err.value.translation_key == "soc_decrease"

    at = dt_util.utcnow() - timedelta(hours=20)
    store.sessions.insert(0, StoredSession(VEHICLE_ID, Session(start=at, end=at)))
    with pytest.raises(ServiceValidationError) as err:
        await _add(hass, entry, vehicle, 20)  # starts at the zero-length session
    assert err.value.translation_key == "session_overlap"
    await _add(hass, entry, vehicle, 21)  # ends at it: touching is allowed
    await _add(hass, entry, vehicle, 4)  # starts where the 5 h ago session ends
    assert len(store.sessions) == 4


async def test_vehicle_totals_rounded(hass: HomeAssistant, zone, freezer) -> None:
    """Vehicle energy and cost states have 2 decimals, not the raw Decimal digits."""
    entry = make_entry()
    vehicle = await _setup(hass, freezer, entry)
    await _add(hass, entry, vehicle, 30, location="Office", energy_kwh=10.3333)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    ids = {
        k: registry.async_get_entity_id("sensor", DOMAIN, f"{VEHICLE_ID}_{k}") for k in VEHICLE_KEYS
    }
    states = {k: hass.states.get(i).state for k, i in ids.items()}
    assert states == {  # cost 10.3333 * 0.16 = 1.653328
        "total_energy": "10.33",
        "total_cost": "1.65",
        "month_energy": "10.33",
        "month_cost": "1.65",
    }
