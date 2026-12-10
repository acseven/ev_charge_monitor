"""delete_session: imported and manual sessions only; readings go back to standalone."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_mock_service

from custom_components.ev_charge_monitor import backfill
from custom_components.ev_charge_monitor.const import DOMAIN
from custom_components.ev_charge_monitor.engine.meter import ReadingKind
from custom_components.ev_charge_monitor.engine.models import SessionFlag
from custom_components.ev_charge_monitor.meter import ISSUE_PREFIX

from .conftest import LOCATION_ID, charge, set_car
from .test_add_session import _month, _snapshot, _totals
from .test_backfill import (
    LOCATION_COST,
    LOCATION_STAT,
    VEHICLE_COST,
    VEHICLE_STAT,
    _continuous,
    _rows,
)
from .test_import import DAY1, _dry_run, _history
from .test_import import _setup as _import_setup
from .test_match import _reading, _session
from .test_meter import PHONE, _call, _setup

H, D = timedelta(hours=1), timedelta(days=1)


async def _delete(hass: HomeAssistant, entry, sid: str, **kw):
    return await _call(hass, "delete_session", config_entry_id=entry.entry_id, session_id=sid, **kw)


async def test_delete_imported_session(hass: HomeAssistant, zone) -> None:
    """Dry run changes nothing; a real delete frees the readings and drops every trace."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE)
    store, meter = entry.runtime_data.store, entry.runtime_data.meters[LOCATION_ID]
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 5 * D
    sid = _session(store, b, 2, 10)
    other = _session(store, b + D, 2, 10)
    r1 = _reading(store, "1000.0", b, ReadingKind.START, sid)
    r2 = _reading(store, "1010.0", b + 2 * H, ReadingKind.END, sid)
    _reading(store, "1010.0", b + D, ReadingKind.START, other)
    store.notifications["evcm_tag"] = {"session_id": sid, "kind": "end", "location_id": LOCATION_ID}
    store.notifications["evcm_keep"] = {"session_id": other, "kind": "end"}
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_PREFIX + sid,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="meter_divergent",
    )
    assert {r.session_id for r in meter.rows()} == {sid, other}
    readings, sessions = [r.to_dict() for r in store.meter_readings], list(store.sessions)
    states = _snapshot(hass)

    dry = await _delete(hass, entry, sid)
    assert dry["dry_run"] is True
    assert dry["session"]["session_id"] == sid
    assert dry["session"]["source"] == "imported"
    assert [(r["reading_id"], r["kind"]) for r in dry["readings"]] == [(r1, "start"), (r2, "end")]
    assert dry["statistics"] == [VEHICLE_STAT, VEHICLE_COST, LOCATION_STAT, LOCATION_COST] + [
        backfill.start_id("vehicle1", LOCATION_ID, q) for q in backfill.START_QUANTITIES
    ]
    assert [r.to_dict() for r in store.meter_readings] == readings
    assert store.sessions == sessions
    assert "evcm_tag" in store.notifications

    real = await _delete(hass, entry, sid, dry_run=False)
    await hass.async_block_till_done()
    assert real == dry | {"dry_run": False}
    assert store.session(sid) is None
    for rid, ts, value in ((r1, b, "1000.0"), (r2, b + 2 * H, "1010.0")):
        r = store.reading(rid)
        assert (r.kind, r.session_id, r.ts, str(r.value_kwh)) == (
            ReadingKind.STANDALONE,
            None,
            ts,
            value,
        )
    assert store.session_reading(other, ReadingKind.START)  # other links stay
    assert set(store.notifications) == {"evcm_keep"}
    cleared = [c.data for c in calls if c.data["message"] == "clear_notification"]
    assert cleared == [{"message": "clear_notification", "data": {"tag": "evcm_tag"}}]
    assert not ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_PREFIX + sid)
    assert [r.session_id for r in meter.rows()] == [other]
    listed = await _call(hass, "get_sessions", config_entry_id=entry.entry_id)
    assert sid not in {s["session_id"] for s in listed["sessions"]}
    assert _snapshot(hass) == states  # session sensors do not change
    assert _totals(hass)[0] == pytest.approx(10)  # the other session only
    assert _month(hass)[::2] == pytest.approx((10, 1))  # the location month total goes down

    with pytest.raises(ServiceValidationError) as err:
        await _delete(hass, entry, sid)
    assert err.value.translation_key == "session_not_found"


async def test_delete_manual_and_refusals(hass: HomeAssistant, zone) -> None:
    entry = await _setup(hass, zone)
    store = entry.runtime_data.store
    b = dt_util.utcnow() - 3 * D
    manual = _session(store, b, 1, 5, SessionFlag.MANUAL)
    live = _session(store, b + D, 1, 5, live=True)
    assert (await _delete(hass, entry, manual, dry_run=False))["session"]["source"] == "manual"
    assert store.session(manual) is None

    async with entry.runtime_data.import_lock:
        with pytest.raises(ServiceValidationError) as err:
            await _delete(hass, entry, _session(store, b + 2 * D, 1, 5))
    assert err.value.translation_key == "import_in_progress"
    for sid, key in ((live, "session_is_live"), ("nope", "session_not_found")):
        with pytest.raises(ServiceValidationError) as err:
            await _delete(hass, entry, sid, dry_run=False)
        assert err.value.translation_key == key
    assert store.session(live)


async def test_delete_rebuilds_series(hass: HomeAssistant, zone, freezer) -> None:
    """The away session's hour goes; later sums drop; live hours stay; location series same."""
    _history(hass, freezer)
    entry, vehicle = await _import_setup(hass, freezer)
    await _dry_run(hass, entry, vehicle, dry_run=False)
    set_car(hass, power=0, status="Idle", soc=50)
    await hass.async_block_till_done()
    await charge(hass, freezer)
    store = entry.runtime_data.store
    away = next(r for r in store.sessions if r.session.start >= DAY1 + D)
    assert away.session.location_id != LOCATION_ID
    assert SessionFlag.IMPORTED in away.session.flags
    vehicle_rows, location_rows = await _rows(hass, VEHICLE_STAT), await _rows(hass, LOCATION_STAT)
    gone = [r for r in vehicle_rows if DAY1 + D <= r[0] < DAY1 + 3 * D]
    assert gone
    energy = sum(r[1] for r in gone)

    real = await _delete(hass, entry, away.session.session_id, dry_run=False)
    # "other" location: no hourly series; its start-family series (N2) only
    assert real["statistics"] == [VEHICLE_STAT, VEHICLE_COST] + [
        backfill.start_id("vehicle1", "other", q) for q in backfill.START_QUANTITIES
    ]

    after = await _rows(hass, VEHICLE_STAT)
    assert [r for r in after if DAY1 + D <= r[0] < DAY1 + 3 * D] == []  # deleted hours gone
    kept = [r for r in vehicle_rows if r not in gone]
    assert [(t, s) for t, s, _ in after] == [(t, s) for t, s, _ in kept]  # live hours are back
    for (t, _, old), (_, _, new) in zip(kept, after, strict=True):
        assert new == pytest.approx(old - (energy if t > DAY1 + D else 0), abs=1e-6)
    _continuous(after)
    assert await _rows(hass, LOCATION_STAT) == location_rows  # other series unchanged


@pytest.mark.parametrize("error", [OSError("disk full"), asyncio.CancelledError()])
async def test_delete_save_fails_undoes_all(hass: HomeAssistant, zone, monkeypatch, error) -> None:
    """A failed or cancelled save: the session, readings, pushes, issue and series stay."""
    entry = await _setup(hass, zone)
    runtime = entry.runtime_data
    store = runtime.store
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 5 * D
    sid = _session(store, b, 2, 10)
    _reading(store, "1000.0", b, ReadingKind.START, sid)
    store.notifications["evcm_tag"] = {"session_id": sid, "kind": "end", "location_id": LOCATION_ID}
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_PREFIX + sid,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="meter_divergent",
    )
    backfill.async_write(runtime)
    series = await _rows(hass, VEHICLE_STAT), await _rows(hass, LOCATION_STAT)
    assert series[0]
    sessions, readings = list(store.sessions), [r.to_dict() for r in store.meter_readings]

    order: list[str] = []
    clear = backfill.async_clear

    async def fail() -> None:
        order.append("save")
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(store, "async_save", fail)  # only this call: unload saves for real
        patch.setattr(
            backfill, "async_clear", lambda h, ids: order.append("clear") or clear(h, ids)
        )
        with pytest.raises(type(error)):
            await _delete(hass, entry, sid, dry_run=False)
    assert order == ["clear", "save", "clear"]  # queued before the save; rebuilt after the undo
    assert store.sessions == sessions
    assert [r.to_dict() for r in store.meter_readings] == readings
    assert "evcm_tag" in store.notifications
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_PREFIX + sid)
    assert (await _rows(hass, VEHICLE_STAT), await _rows(hass, LOCATION_STAT)) == series


async def test_delete_undo_keeps_changes_made_during_save(
    hass: HomeAssistant, zone, monkeypatch
) -> None:
    """The undo puts back this delete only: a session or reading added meanwhile stays."""
    entry = await _setup(hass, zone)
    runtime = entry.runtime_data
    store = runtime.store
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 5 * D
    sid = _session(store, b, 2, 10)
    r1 = _reading(store, "1000.0", b, ReadingKind.START, sid)
    r2 = _reading(store, "1010.0", b + 2 * H, ReadingKind.END, sid)
    backfill.async_write(runtime)
    added: dict[str, str] = {}

    async def fail() -> None:
        added["live"] = _session(store, b + 2 * D, 1, 5, live=True)  # a live session ended
        added["reading"] = _reading(store, "1020.0", b + 3 * D)
        i = next(i for i, r in enumerate(store.meter_readings) if r.reading_id == r2)
        store.meter_readings[i] = dataclasses.replace(store.meter_readings[i], value_kwh=1011)
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(store, "async_save", fail)
        with pytest.raises(OSError, match="disk full"):
            await _delete(hass, entry, sid, dry_run=False)
    assert store.session(sid)
    assert store.session(added["live"])
    assert store.reading(added["reading"])
    assert (store.reading(r1).kind, store.reading(r1).session_id) == (ReadingKind.START, sid)
    edited = store.reading(r2)  # edited meanwhile: kept as it is now
    assert (edited.kind, edited.session_id, edited.value_kwh) == (
        ReadingKind.STANDALONE,
        None,
        1011,
    )
    hours = {t: state for t, state, _ in await _rows(hass, VEHICLE_STAT)}
    assert hours[b] == pytest.approx(5)  # the deleted session is back in the series
    assert hours[b + 2 * D] == pytest.approx(5)  # and the live session's hour stays
