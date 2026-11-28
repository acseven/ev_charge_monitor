"""Meter locations: PR #3 review findings (one test per finding)."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed, async_mock_service

from custom_components.ev_charge_monitor.const import DOMAIN
from custom_components.ev_charge_monitor.engine.meter import ReadingKind
from custom_components.ev_charge_monitor.meter import parse_kwh

from .conftest import LOCATION_ID, advance, charge, set_car
from .test_meter import PHONE, _call, _device, _setup, _state, _tap

NOTE_ID = f"{DOMAIN}_meter_{LOCATION_ID}"


def _notes(hass: HomeAssistant) -> dict:
    return persistent_notification._async_get_or_create_notifications(hass)


async def _sessions(hass, entry, freezer, n=1):
    for _ in range(n):
        await charge(hass, freezer)
    return [r.session.session_id for r in entry.runtime_data.store.sessions]


async def test_use_on_end_push_is_verified(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 1: "Use" on both pushes never gives a false divergent."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE, repairs_issue=True)
    set_car(hass, power=7000, status="Charging", soc=50)
    await advance(hass, freezer, 37)  # car kWh not on a 0.1 step
    _tap(hass, calls[0].data, "USE")
    set_car(hass, power=0, status="Complete", soc=60)
    await advance(hass, freezer, 20)
    _tap(hass, calls[-1].data, "USE")
    await hass.async_block_till_done()
    assert entry.runtime_data.store.sessions[-1].meter_mark == "verified"
    assert not ir.async_get(hass).issues


async def test_naive_datetime_is_local(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 2: a naive UI date / time is local time."""
    entry = await _setup(hass, zone)
    naive = datetime(2026, 11, 1, 10, 0)
    await _call(
        hass,
        "add_meter_reading",
        config_entry_id=entry.entry_id,
        location=_device(hass, entry),
        kind="standalone",
        value_kwh=1001,
        datetime=naive,
    )
    reading = entry.runtime_data.store.meter_readings[-1]
    assert reading.ts == dt_util.as_utc(naive)


async def test_backfill_older_session(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 3: readings take the session times, so an older session can be completed later."""
    entry = await _setup(hass, zone)
    old, new = await _sessions(hass, entry, freezer, 2)
    base = {"config_entry_id": entry.entry_id}
    await _call(
        hass, "set_session_meter", **base, session_id=new, start_reading=1010, end_reading=1017
    )
    result = await _call(
        hass, "set_session_meter", **base, session_id=old, start_reading=1000, end_reading=1007
    )
    assert result["status"] == "verified"
    rec = entry.runtime_data.store.session(old)
    start = entry.runtime_data.store.session_reading(old, ReadingKind.START)
    assert start.ts == rec.session.start


async def test_values_float_and_range(hass: HomeAssistant, zone, freezer) -> None:
    """Findings 4 and 5: UI floats via str; one range check; strict push text."""
    entry = await _setup(hass, zone)
    await charge(hass, freezer)
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}
    await _call(hass, "add_meter_reading", **base, kind="start", value_kwh=1000.04)
    assert entry.runtime_data.store.meter_readings[-1].value_kwh == Decimal("1000.0")
    for bad in (1e30, -1, float("nan")):
        with pytest.raises((ServiceValidationError, ValueError)):
            await _call(hass, "add_meter_reading", **base, kind="end", value_kwh=bad)
    assert parse_kwh("4812,6") == Decimal("4812.6")
    for text in ("1e3", "1_000", "-1", "", "nan", "1.2.3"):
        assert parse_kwh(text) is None


async def test_restore_issue_and_notification(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 6: a reload rebuilds the Repairs issue and the persistent notification."""
    entry = await _setup(hass, zone, repairs_issue=True)
    old, _ = await _sessions(hass, entry, freezer, 2)
    await _call(
        hass,
        "set_session_meter",
        config_entry_id=entry.entry_id,
        session_id=old,
        start_reading=1000,
        end_reading=1012,
    )
    issue = f"meter_divergent_{old}"
    ir.async_delete_issue(hass, DOMAIN, issue)
    persistent_notification.async_dismiss(hass, NOTE_ID)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue)
    assert NOTE_ID in _notes(hass)


async def test_meter_since_and_no_reminder_burst(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 7: sessions before meter mode do not count; no reminders for old sessions."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE, remind_after_h=1)
    await charge(hass, freezer)
    meter = entry.runtime_data.meters[LOCATION_ID]
    meter.since = dt_util.utcnow()
    entry.runtime_data.async_notify()
    await hass.async_block_till_done()
    assert _state(hass, "sensor", "meter_to_complete").state == "0"

    meter.since = datetime.min.replace(tzinfo=dt_util.UTC)
    sent = len(calls)
    freezer.tick(timedelta(hours=3))  # tick missed: the session is now too old to remind
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == sent


async def test_chain_monotonic_on_edit(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 8: an edit cannot go above the next reading."""
    entry = await _setup(hass, zone)
    [sid] = await _sessions(hass, entry, freezer)
    base = {"config_entry_id": entry.entry_id}
    await _call(
        hass, "set_session_meter", **base, session_id=sid, start_reading=1000, end_reading=1007
    )
    start = entry.runtime_data.store.session_reading(sid, ReadingKind.START)
    with pytest.raises(ServiceValidationError):
        await _call(hass, "edit_meter_reading", **base, reading_id=start.reading_id, value_kwh=1010)


async def test_unknown_session(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 9: a reading needs a session at this location."""
    entry = await _setup(hass, zone)
    with pytest.raises(ServiceValidationError):
        await _call(
            hass,
            "add_meter_reading",
            config_entry_id=entry.entry_id,
            location=_device(hass, entry),
            kind="start",
            value_kwh=1000,
            session_id="nope",
        )


async def test_refused_push_value(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 10: a refused typed value sends a push that says why, and asks again."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE)
    await charge(hass, freezer)
    end = calls[-1].data
    _tap(hass, end, "ENTER", "1e3")
    await hass.async_block_till_done()
    refused = calls[-1].data
    assert refused["title"] == "Reading not saved"
    assert refused["data"]["tag"] == end["data"]["tag"]
    assert not entry.runtime_data.store.meter_readings


async def test_set_session_meter_atomic(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 11: a bad end reading also keeps the start reading out."""
    entry = await _setup(hass, zone)
    [sid] = await _sessions(hass, entry, freezer)
    with pytest.raises(ServiceValidationError):
        await _call(
            hass,
            "set_session_meter",
            config_entry_id=entry.entry_id,
            session_id=sid,
            start_reading=1000,
            end_reading=990,
        )
    assert not entry.runtime_data.store.meter_readings


async def test_no_repeat_push_and_accepted_kept(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 12: a note-only edit keeps "accepted" and sends nothing; Accept needs divergent."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE)
    [sid] = await _sessions(hass, entry, freezer)
    base = {"config_entry_id": entry.entry_id}
    await _call(
        hass,
        "set_session_meter",
        **base,
        session_id=sid,
        start_reading=1000,
        end_reading=1012,
        accept=True,
    )
    rec = entry.runtime_data.store.session(sid)
    assert rec.meter_mark == "accepted"
    sent = len(calls)
    end = entry.runtime_data.store.session_reading(sid, ReadingKind.END)
    await _call(hass, "edit_meter_reading", **base, reading_id=end.reading_id, note="ok")
    assert rec.meter_mark == "accepted"
    assert len(calls) == sent
    await _call(hass, "edit_meter_reading", **base, reading_id=end.reading_id, value_kwh=1007)
    assert rec.meter_mark == "verified"
    assert entry.runtime_data.meters[LOCATION_ID].accept(sid) is False
    assert rec.meter_mark == "verified"


async def test_no_end_push_when_end_reading_exists(hass: HomeAssistant, zone, freezer) -> None:
    """on_ended: no end push when the end reading was given during the charge."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE)
    set_car(hass, power=7000, status="Charging", soc=50)
    await advance(hass, freezer, 30)
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}
    live = next(iter(entry.runtime_data.vehicles.values())).live()
    for kind, value in (("start", 1000), ("end", 1003.5)):
        await _call(
            hass,
            "add_meter_reading",
            **base,
            kind=kind,
            value_kwh=value,
            session_id=live.session_id,
        )
    set_car(hass, power=0, status="Complete", soc=55)
    await advance(hass, freezer, 20)
    tags = [c.data.get("data", {}).get("tag", "") for c in calls]
    assert not any(t.endswith("_end") for t in tags)
    assert entry.runtime_data.store.sessions[-1].meter_mark == "verified"


async def test_tags_cleared_when_complete(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 14: a complete session forgets its tags and clears its pushes."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE)
    [sid] = await _sessions(hass, entry, freezer)
    await _call(
        hass,
        "set_session_meter",
        config_entry_id=entry.entry_id,
        session_id=sid,
        start_reading=1000,
        end_reading=1007,
    )
    await hass.async_block_till_done()
    assert not entry.runtime_data.store.notifications
    cleared = {c.data["data"]["tag"] for c in calls if c.data["message"] == "clear_notification"}
    assert cleared == {f"evcm_{sid[:12]}_start", f"evcm_{sid[:12]}_end"}


async def test_month_rollover(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 16: the location month sensors restart at midnight on the 1st."""
    tz = dt_util.get_default_time_zone()
    freezer.move_to(datetime(2026, 11, 30, 22, 0, tzinfo=tz))
    await _setup(hass, zone)
    await charge(hass, freezer)
    assert float(_state(hass, "sensor", "location_month_energy").state) > 0
    midnight = datetime(2026, 12, 1, 0, 0, 1, tzinfo=tz)
    freezer.move_to(midnight)
    async_fire_time_changed(hass, midnight)
    await hass.async_block_till_done()
    assert float(_state(hass, "sensor", "location_month_energy").state) == 0


async def test_discarded_session_clears_start_push(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 18: a discarded session leaves no push, tag or reading."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE)
    set_car(hass, power=7000, status="Charging", soc=50)
    await advance(hass, freezer, 1)
    await _call(
        hass,
        "add_meter_reading",
        config_entry_id=entry.entry_id,
        location=_device(hass, entry),
        kind="start",
        value_kwh=1000,
    )
    set_car(hass, power=0, status="Complete", soc=50)
    await advance(hass, freezer, 20)
    store = entry.runtime_data.store
    assert not store.sessions
    assert not store.notifications
    assert not store.meter_readings
    assert calls[-1].data["message"] == "clear_notification"


async def test_meter_mode_none_cleans_up(hass: HomeAssistant, zone, freezer) -> None:
    """Finding 18: back to meter mode none removes the notification and meter entities."""
    entry = await _setup(hass, zone)
    await charge(hass, freezer)
    assert NOTE_ID in _notes(hass)
    sub = entry.subentries[LOCATION_ID]
    data = {k: v for k, v in sub.data.items() if k != "meter"} | {"meter_mode": "none"}
    hass.config_entries.async_update_subentry(entry, sub, data=data)
    await hass.async_block_till_done()
    assert NOTE_ID not in _notes(hass)
    unique = {
        e.unique_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }
    assert not any(u.startswith(f"{LOCATION_ID}_meter_") for u in unique)
    assert LOCATION_ID not in entry.runtime_data.store.meter_since
