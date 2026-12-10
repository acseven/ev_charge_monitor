"""Meter locations: notifications, actions, cross-check, Repairs, sensors, export (slice 2)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.components import persistent_notification
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockUser, async_fire_time_changed, async_mock_service

from custom_components.ev_charge_monitor.const import DOMAIN

from .conftest import (
    LOCATION_ID,
    OFFICE,
    TRACKER,
    VEHICLE_ID,
    advance,
    charge,
    make_entry,
    set_car,
)

PHONE = "mobile_app_phone"  # generic test target (privacy rule)
ADMIN_ID = "admin_user"  # owner of the phone that taps the actions (admin gate, S1b)


def meter_entry(**meter):
    """Entry whose location has its own meter (initial 1000 kWh)."""
    entry = make_entry()
    sub = entry.subentries[LOCATION_ID]
    data = dict(sub.data) | {
        "meter_mode": "manual",
        "meter": {"meter_decimals": 1, "meter_initial_kwh": 1000, "check_pct": 20} | meter,
    }
    object.__setattr__(sub, "data", data)  # ponytail: frozen dataclass, test-only override
    return entry


async def _setup(hass: HomeAssistant, zone, **meter):
    admins = await hass.auth.async_get_group(GROUP_ID_ADMIN)
    MockUser(id=ADMIN_ID, groups=[admins]).add_to_hass(hass)
    set_car(hass, power=0, status="Idle", soc=50)
    entry = meter_entry(**meter)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _state(hass: HomeAssistant, domain: str, key: str):
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{LOCATION_ID}_{key}")
    assert entity_id, key
    return hass.states.get(entity_id)


async def _call(hass: HomeAssistant, name: str, response: bool = True, **data):
    return await hass.services.async_call(
        DOMAIN, name, data, blocking=True, return_response=response
    )


def _device(hass: HomeAssistant, entry) -> str:
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier((DOMAIN, LOCATION_ID), entry.entry_id)
    assert device
    return device.id


def _tap(
    hass: HomeAssistant,
    note: dict,
    verb: str,
    reply: str | None = None,
    user_id: str | None = ADMIN_ID,
) -> None:
    """Tap a push action, as HA fires it: the context is the phone owner (``user_id``)."""
    action = next(a for a in note["data"]["actions"] if a["action"].startswith(f"EVCM_{verb}_"))
    hass.bus.async_fire(
        "mobile_app_notification_action",
        {"action": action["action"], "reply_text": reply},
        context=Context(user_id=user_id),
    )


async def test_notifications_flow_verified(hass: HomeAssistant, zone, freezer) -> None:
    """Start and end requests come pre-filled; taps store readings; meter kWh prices the session."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE, repairs_issue=True)
    set_car(hass, power=7000, status="Charging", soc=50)
    await advance(hass, freezer, 30)
    start = calls[0].data
    assert [a["title"] for a in start["data"]["actions"]] == ["Use 1000.0", "Enter value"]
    _tap(hass, start, "USE")
    await advance(hass, freezer, 30)
    set_car(hass, power=0, status="Complete", soc=60)
    await advance(hass, freezer, 20)

    end = calls[1].data
    assert end["data"]["actions"][0]["title"] == "Use 1007.0"  # start + car kWh
    assert end["data"]["actions"][1]["behavior"] == "textInput"
    _tap(hass, end, "ENTER", "1007,5")
    await hass.async_block_till_done()

    store = entry.runtime_data.store
    assert {r.source for r in store.meter_readings} == {"notification"}
    rec = store.sessions[-1]
    assert rec.meter_mark == "verified"
    assert float(rec.session.cost.total) == pytest.approx(7.5 * 0.16)  # Q11: meter kWh
    assert float(_state(hass, "sensor", "meter_month_energy").state) == pytest.approx(7.5)
    assert _state(hass, "sensor", "meter_to_complete").state == "0"
    assert not ir.async_get(hass).issues


async def test_divergent_repairs_and_accept(hass: HomeAssistant, zone, freezer) -> None:
    """Divergence: Fix/Accept push and a Repairs issue; Accept clears the issue."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE, repairs_issue=True)
    await charge(hass, freezer)
    sid = entry.runtime_data.store.sessions[-1].session.session_id

    result = await _call(
        hass,
        "set_session_meter",
        config_entry_id=entry.entry_id,
        session_id=sid,
        start_reading=1000,
        end_reading=1012,
    )
    assert result["status"] == "divergent"
    assert result["check"]["status"] == "pct_above"
    issue_id = f"meter_divergent_{sid}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert _state(hass, "sensor", "meter_divergent").state == "1"

    check = calls[-1].data
    assert [a["title"] for a in check["data"]["actions"]] == ["Fix reading", "Accept"]
    _tap(hass, check, "ACCEPT")
    await hass.async_block_till_done()
    assert entry.runtime_data.store.sessions[-1].meter_mark == "accepted"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_actions_and_export(hass: HomeAssistant, zone, freezer) -> None:
    """Add / edit / delete readings, validation errors and the export text."""
    hass.config.language = "pt"
    entry = await _setup(hass, zone)
    location = _device(hass, entry)
    base = {"config_entry_id": entry.entry_id, "location": location}

    with pytest.raises(ServiceValidationError):
        await _call(hass, "add_meter_reading", **base, kind="end", value_kwh=1005)
    await charge(hass, freezer)
    with pytest.raises(ServiceValidationError):  # below the initial reading
        await _call(hass, "add_meter_reading", **base, kind="start", value_kwh=990)

    start = await _call(hass, "add_meter_reading", **base, kind="start", value_kwh=1000)
    end = await _call(hass, "add_meter_reading", **base, kind="end", value_kwh=1020)
    assert end["session_id"] == start["session_id"]
    assert end["warnings"] == ["inconsistent_with_car"]
    fixed = await _call(
        hass,
        "edit_meter_reading",
        config_entry_id=entry.entry_id,
        reading_id=end["reading_id"],
        value_kwh=1007.4,
    )
    assert fixed["check"]["status"] == "ok"

    export = await _call(hass, "export_meter_readings", **base, format="tsv")
    assert export["summary"]["sessions"] == 1
    assert export["rows"][0]["status"] == "verified"
    assert export["rows"][0]["source"] == "live"
    assert export["rows"][0]["meter_kwh"] == pytest.approx(7.4)
    lines = export["text"].splitlines()
    assert "7,400" in lines[1]  # pt: comma decimals
    assert lines[0].startswith("Sessão\t")  # Q5: pt labels
    assert lines[1].endswith("\tVerificada")
    md = await _call(
        hass, "export_meter_readings", **base, format="markdown", decimal_separator="."
    )
    assert md["text"].startswith("| Sessão |")
    hass.config.language = "en"
    en = await _call(hass, "export_meter_readings", **base, format="markdown")
    assert en["text"].startswith("| Session |")
    assert en["text"].splitlines()[2].endswith("| verified |")

    office = await _call(hass, "get_sessions", config_entry_id=entry.entry_id, location=location)
    assert office["totals"]["sessions"] == 1

    await _call(
        hass,
        "delete_meter_reading",
        response=False,
        config_entry_id=entry.entry_id,
        reading_id=end["reading_id"],
    )
    assert _state(hass, "sensor", "meter_to_complete").state == "1"
    with pytest.raises(ServiceValidationError):
        await _call(
            hass, "edit_meter_reading", config_entry_id=entry.entry_id, reading_id="nope"
        )


async def test_dashboard_box_and_buttons(hass: HomeAssistant, zone, freezer) -> None:
    """Type a value in the number box, press register; no target: persistent notification."""
    await _setup(hass, zone)
    await charge(hass, freezer)
    notifications = persistent_notification._async_get_or_create_notifications(hass)
    assert f"{DOMAIN}_meter_{LOCATION_ID}" in notifications

    box = _state(hass, "number", "meter_reading").entity_id
    start_btn = _state(hass, "button", "meter_register_start").entity_id
    end_btn = _state(hass, "button", "meter_register_end").entity_id
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("button", "press", {"entity_id": end_btn}, blocking=True)
    for value, button in ((1000, start_btn), (1007.5, end_btn)):
        await hass.services.async_call(
            "number", "set_value", {"entity_id": box, "value": value}, blocking=True
        )
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    assert _state(hass, "sensor", "meter_to_complete").state == "0"
    assert f"{DOMAIN}_meter_{LOCATION_ID}" not in notifications


async def test_end_reminder_once(hass: HomeAssistant, zone, freezer) -> None:
    """One reminder when the end reading is still missing after remind_after_h."""
    calls = async_mock_service(hass, "notify", PHONE)
    await _setup(hass, zone, notify_target=PHONE, remind_after_h=1)
    await charge(hass, freezer)
    sent = len(calls)
    for _ in range(2):
        freezer.tick(timedelta(hours=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert len(calls) == sent + 1
    assert calls[-1].data["title"] == "End reading missing"


async def test_negative_session_energy_refused(hass: HomeAssistant, zone, freezer) -> None:
    """B2: end below start with meter swap -> clear error, nothing stored."""
    entry = await _setup(hass, zone)
    await charge(hass, freezer)
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}
    await _call(hass, "add_meter_reading", **base, kind="start", value_kwh=1000)
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "add_meter_reading", **base, kind="end", value_kwh=990, meter_swap=True)
    assert err.value.translation_key == "negative_session_energy"
    sid = entry.runtime_data.store.sessions[-1].session.session_id
    with pytest.raises(ServiceValidationError):
        await _call(
            hass,
            "set_session_meter",
            config_entry_id=entry.entry_id,
            session_id=sid,
            start_reading=1000,
            end_reading=990,
        )
    assert len(entry.runtime_data.store.meter_readings) == 1


@pytest.mark.parametrize("registered", [False, True])
async def test_notify_logs_have_no_name_and_no_error_text(
    hass: HomeAssistant, zone, freezer, caplog, registered: bool
) -> None:
    """Logs name the location by id; a push error logs its class only (privacy rule)."""

    def reject(data):
        raise HomeAssistantError("secret detail")  # not blocking: only a schema raises here

    if registered:
        hass.services.async_register("notify", PHONE, lambda call: None, schema=reject)
    entry = await _setup(hass, zone, notify_target=PHONE)
    await charge(hass, freezer)
    await hass.async_block_till_done()
    logs = [r.getMessage() for r in caplog.records if r.name.endswith("meter")]
    expected = "push failed: HomeAssistantError" if registered else "notify target not found"
    assert [m for m in logs if expected in m], logs
    assert all(LOCATION_ID in m for m in logs)
    title = entry.subentries[LOCATION_ID].title
    assert not any(title in m or "secret detail" in m for m in logs)


async def test_late_resolve_saves_at_once(hass: HomeAssistant, zone, freezer, hass_storage) -> None:
    """R11: a late location resolve is on disk before the save delay, with the start push."""
    async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE)
    set_car(hass, power=7000, status="Charging", soc=50, where=None)  # tracker unavailable
    await advance(hass, freezer, 1)
    key = f"{DOMAIN}.{entry.entry_id}"
    assert hass_storage[key]["data"]["detectors"][VEHICLE_ID]["location_id"] == "unknown"

    hass.states.async_set(TRACKER, "not_home", {**OFFICE, "gps_accuracy": 5})
    set_car(hass, power=7100, status="Charging", soc=50)  # next sample; no time passes
    await hass.async_block_till_done()
    # An unclean stop now loses whatever the 10 s save delay still holds: read the disk copy.
    data = hass_storage[key]["data"]
    assert data["detectors"][VEHICLE_ID]["location_id"] == LOCATION_ID
    assert [n["kind"] for n in data["notifications"].values()] == ["start"]


async def test_session_row_meter_object_and_missing(hass: HomeAssistant, zone, freezer) -> None:
    """N3 and N5: the ``meter`` object of each status, and ``missing`` in the sensor and the row."""
    from custom_components.ev_charge_monitor.engine.meter import MeterMark, ReadingKind

    from .test_match import H, _reading, _session

    entry = await _setup(hass, zone)
    freezer.tick(12 * H)  # the sessions come after the meter mode start
    store, meter = entry.runtime_data.store, entry.runtime_data.meters[LOCATION_ID]
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 10 * H
    ok = _session(store, b, 1, 5, live=True)
    div = _session(store, b + 2 * H, 1, 5, live=True)
    acc = _session(store, b + 4 * H, 1, 5, live=True)
    no_end = _session(store, b + 6 * H, 1, 5, live=True)
    no_start = _session(store, b + 7 * H, 1, 5, live=True)
    both = _session(store, b + 8 * H, 1, 5, live=True)
    for sid, t, v0, v1 in ((ok, b, "1000.0", "1005.0"), (div, b + 2 * H, "1005.0", "1015.0"),
                           (acc, b + 4 * H, "1015.0", "1020.0")):
        _reading(store, v0, t, ReadingKind.START, sid)
        _reading(store, v1, t + H, ReadingKind.END, sid)
    store.session(ok).meter_mark = MeterMark.VERIFIED
    store.session(div).meter_mark = MeterMark.DIVERGENT
    store.session(acc).meter_mark = MeterMark.ACCEPTED
    _reading(store, "1020.0", b + 6 * H, ReadingKind.START, no_end)
    _reading(store, "1025.0", b + 8 * H, ReadingKind.END, no_start)
    meter.changed(None)
    await hass.async_block_till_done()

    rows = (await _call(hass, "get_sessions", config_entry_id=entry.entry_id))["sessions"]
    by_id = {r["session_id"]: r["meter"] for r in rows}
    assert {k: by_id[k]["status"] for k in by_id} == {
        ok: "verified", div: "divergent", acc: "accepted",
        no_end: "to_complete", no_start: "to_complete", both: "to_complete",
    }
    assert by_id[ok]["kwh"] == 5.0
    assert by_id[div]["kwh"] == 10.0
    assert by_id[ok]["start"] == {
        "reading_id": by_id[ok]["start"]["reading_id"], "value_kwh": 1000.0, "at": b.isoformat()
    }
    assert by_id[ok]["missing"] is None
    assert by_id[no_end] | {"start": None} == {
        "start": None, "end": None, "kwh": None, "status": "to_complete", "missing": "end"
    }
    assert by_id[no_start]["start"] is None
    assert by_id[no_start]["end"]["value_kwh"] == 1025.0
    missing = {no_end: "end", no_start: "start", both: "both"}
    assert {k: by_id[k]["missing"] for k in missing} == missing
    assert _state(hass, "sensor", "meter_to_complete").attributes["missing"] == missing
