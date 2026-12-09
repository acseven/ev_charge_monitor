"""Admin gate (plan v0.3, section 3.2, slice S1b): edit actions and phone actions."""

from __future__ import annotations

import json
import logging
from datetime import timedelta

import pytest
from homeassistant.auth.const import GROUP_ID_READ_ONLY, GROUP_ID_USER
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockUser, async_mock_service
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from custom_components.ev_charge_monitor.const import DOMAIN
from custom_components.ev_charge_monitor.engine.models import SessionFlag

from .conftest import VEHICLE_ID, charge
from .test_import import DAY1, NOW, PERIOD, _history
from .test_meter import ADMIN_ID, PHONE, _device, _setup, _state, _tap

READ_ONLY = "read_only"
NO_USER = "no_user"
USER = "user"  # a plain non-admin user: HA lets it control entities
UNKNOWN = "ghost"  # a user id HA does not know (deleted user)


def _vehicle(hass: HomeAssistant, entry) -> str:
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, VEHICLE_ID), entry.entry_id)
    assert device
    return device.id


async def _prep_call(hass: HomeAssistant, name: str, **data):
    """A call without a user id (allowed): builds the state that a gated call needs."""
    return await hass.services.async_call(DOMAIN, name, data, blocking=True, return_response=True)


async def _reading(hass: HomeAssistant, entry) -> dict:
    location = _device(hass, entry)
    added = await _prep_call(
        hass,
        "add_meter_reading",
        config_entry_id=entry.entry_id,
        location=location,
        kind="start",
        value_kwh=1000,
    )
    return {"reading_id": added["reading_id"]}


async def _manual(hass: HomeAssistant, entry) -> dict:
    start = dt_util.utcnow() - timedelta(days=2)
    added = await _prep_call(
        hass,
        "add_session",
        config_entry_id=entry.entry_id,
        vehicle=_vehicle(hass, entry),
        start=start,
        end=start + timedelta(hours=1),
        energy_kwh=5,
    )
    return {"session_id": added["session"]["session_id"], "dry_run": False}


def _implausible(entry, sid: str) -> dict:
    entry.runtime_data.store.session(sid).session.flags.add(SessionFlag.IMPLAUSIBLE)
    return {"session_id": sid}


async def _data(hass: HomeAssistant, entry, sid: str, name: str) -> dict:
    """Valid data for each gated action; the state it needs is built first."""
    location = _device(hass, entry)
    now = dt_util.utcnow()
    if name in ("edit_meter_reading", "delete_meter_reading"):
        data = await _reading(hass, entry)
        return data | ({"value_kwh": 1000.5} if name == "edit_meter_reading" else {})
    if name == "delete_session":
        return await _manual(hass, entry)
    if name == "accept_session":
        return _implausible(entry, sid)
    start = now - timedelta(days=3)
    return {
        "set_session_cost": {"session_id": sid, "cost": 1.5},
        "set_session_meter": {"session_id": sid, "start_reading": 1000, "end_reading": 1007},
        "add_meter_reading": {"location": location, "kind": "start", "value_kwh": 1000},
        "add_session": {
            "vehicle": _vehicle(hass, entry),
            "start": start,
            "end": start + timedelta(hours=1),
            "energy_kwh": 5,
        },
        "import_sessions": {
            "vehicle": _vehicle(hass, entry),
            "start": DAY1.date(),
            "end": DAY1.date() + timedelta(days=9),
            "periods": [PERIOD],
        },
        "match_meter_readings": {
            "location": location,
            "start": now - timedelta(days=1),
            "end": now,
            "dry_run": False,
        },
    }[name]


GATED = (
    "set_session_cost",
    "accept_session",
    "set_session_meter",
    "add_meter_reading",
    "edit_meter_reading",
    "delete_meter_reading",
    "delete_session",
    "add_session",
    "import_sessions",
    "match_meter_readings",
)


async def _user(hass: HomeAssistant, who: str) -> str | None:
    """User id for ``who``: the admin of ``_setup``, a new non-admin user, unknown, or none."""
    if who in (READ_ONLY, USER):
        group_id = GROUP_ID_READ_ONLY if who == READ_ONLY else GROUP_ID_USER
        group = await hass.auth.async_get_group(group_id)
        return MockUser(id=who, groups=[group]).add_to_hass(hass).id
    return {NO_USER: None, UNKNOWN: UNKNOWN}.get(who, ADMIN_ID)


def _dump(entry) -> str:
    return json.dumps(entry.runtime_data.store._data(), default=str, sort_keys=True)


async def _world(hass: HomeAssistant, zone, freezer, name: str = ""):
    """A meter location with one detected session; no push target (no phone).

    For import_sessions: recorder history first, then no live session (nothing blocks the range).
    """
    if name == "import_sessions":
        _history(hass, freezer)
        freezer.move_to(NOW)
        entry = await _setup(hass, zone)
        await async_wait_recording_done(hass)
        return entry, None
    entry = await _setup(hass, zone)
    await charge(hass, freezer)
    return entry, entry.runtime_data.store.sessions[-1].session.session_id


@pytest.mark.parametrize("name", GATED)
@pytest.mark.parametrize("who", ["admin", NO_USER, READ_ONLY])
async def test_gated_actions(hass: HomeAssistant, zone, freezer, name: str, who: str) -> None:
    """Admin and no user id: the action runs. Read-only user: Unauthorized, Store unchanged."""
    entry, sid = await _world(hass, zone, freezer, name)
    data = {"config_entry_id": entry.entry_id} | await _data(hass, entry, sid, name)
    await hass.async_block_till_done()
    context = Context(user_id=await _user(hass, who))
    before = _dump(entry)

    async def call():
        return await hass.services.async_call(
            DOMAIN,
            name,
            data,
            blocking=True,
            context=context,
            return_response=name != "delete_meter_reading",
        )

    if who == READ_ONLY:
        with pytest.raises(Unauthorized) as err:
            await call()
        assert err.value.translation_key == "admin_required"
        await hass.async_block_till_done()
        assert _dump(entry) == before
    else:
        await call()


async def test_unknown_user_refused(hass: HomeAssistant, zone, freezer) -> None:
    """A user id that HA does not know is refused like a non-administrator."""
    entry, sid = await _world(hass, zone, freezer)
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "set_session_cost",
            {"config_entry_id": entry.entry_id, "session_id": sid, "cost": 1},
            blocking=True,
            context=Context(user_id="ghost"),
            return_response=True,
        )


async def test_read_actions_open(hass: HomeAssistant, zone, freezer) -> None:
    """get_sessions, get_monthly_totals and export_meter_readings stay open to a read-only user."""
    entry, _ = await _world(hass, zone, freezer)
    context = Context(user_id=await _user(hass, READ_ONLY))
    for name, data in (
        ("get_sessions", {}),
        ("get_monthly_totals", {}),
        ("export_meter_readings", {"location": _device(hass, entry)}),
    ):
        await hass.services.async_call(
            DOMAIN,
            name,
            {"config_entry_id": entry.entry_id} | data,
            blocking=True,
            context=context,
            return_response=True,
        )


async def _start_push(hass: HomeAssistant, zone, freezer):
    """A meter location with a phone: the start request push of a new session."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE)
    await charge(hass, freezer)
    return entry, calls[0].data


async def test_phone_action_admin(hass: HomeAssistant, zone, freezer) -> None:
    """Phone owner is an administrator: USE stores the reading and the tag goes."""
    entry, push = await _start_push(hass, zone, freezer)
    store = entry.runtime_data.store
    tag = push["data"]["tag"]
    _tap(hass, push, "USE")
    await hass.async_block_till_done()
    assert [r.source for r in store.meter_readings] == ["notification"]
    assert tag not in store.notifications


@pytest.mark.parametrize("who", [NO_USER, READ_ONLY, UNKNOWN])
@pytest.mark.parametrize("verb", ["USE", "ACCEPT"])
async def test_phone_action_refused(
    hass: HomeAssistant, zone, freezer, caplog, who: str, verb: str
) -> None:
    """Read-only owner or no user id: nothing changes, the tag stays, one warning, no push."""
    entry, push = await _start_push(hass, zone, freezer)
    store = entry.runtime_data.store
    sid = store.sessions[-1].session.session_id
    if verb == "ACCEPT":  # a divergent session: the push offers Fix / Accept
        calls = async_mock_service(hass, "notify", PHONE)
        await _prep_call(
            hass,
            "set_session_meter",
            config_entry_id=entry.entry_id,
            session_id=sid,
            start_reading=1000,
            end_reading=1020,
        )
        push = calls[-1].data
        calls.clear()
    else:
        calls = async_mock_service(hass, "notify", PHONE)
    await hass.async_block_till_done()
    before, tag = _dump(entry), push["data"]["tag"]
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        _tap(hass, push, verb, user_id=await _user(hass, who))
        await hass.async_block_till_done()
    assert _dump(entry) == before
    assert tag in store.notifications
    assert not calls  # no reply push
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warnings] == [
        "Meter action refused: the phone owner is not an administrator"
    ]


@pytest.mark.parametrize("who", ["admin", NO_USER, USER])
async def test_dashboard_entities(hass: HomeAssistant, zone, freezer, who: str) -> None:
    """Register button and last session cost box: same rule as the actions they mirror."""
    entry, _ = await _world(hass, zone, freezer)
    context = Context(user_id=await _user(hass, who))
    box = _state(hass, "number", "meter_reading").entity_id
    button = _state(hass, "button", "meter_register_start").entity_id
    registry = er.async_get(hass)
    cost = registry.async_get_entity_id("number", DOMAIN, f"{VEHICLE_ID}_last_session_cost")
    assert cost
    assert hass.states.get(cost).state != "unavailable"
    await hass.services.async_call(
        "number", "set_value", {"entity_id": box, "value": 1000}, blocking=True
    )  # the typed value is not stored: open to all
    before = _dump(entry)
    for domain, service, data in (
        ("button", "press", {"entity_id": button}),
        ("number", "set_value", {"entity_id": cost, "value": 3.21}),
    ):
        call = hass.services.async_call(domain, service, data, blocking=True, context=context)
        if who == USER:
            with pytest.raises(Unauthorized):
                await call
        else:
            await call
    await hass.async_block_till_done()
    store = entry.runtime_data.store
    if who == USER:
        assert _dump(entry) == before
    else:
        assert [r.source for r in store.meter_readings] == ["dashboard"]
        assert float(store.sessions[-1].session.cost.total) == pytest.approx(3.21)
