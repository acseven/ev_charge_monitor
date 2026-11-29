"""import_sessions marks implausible sessions; they count nowhere until accept_session."""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.ev_charge_monitor import backfill
from custom_components.ev_charge_monitor.const import DOMAIN
from custom_components.ev_charge_monitor.engine.models import SessionFlag

from .conftest import LOCATION_ID
from .test_add_session import _month
from .test_add_session import _totals as _vehicle
from .test_backfill import LOCATION_STAT, VEHICLE_STAT, _rows
from .test_import import _dry_run, _history, _imported_notes, _setup

IMPLAUSIBLE, CONFIRMED = SessionFlag.IMPLAUSIBLE, SessionFlag.CONFIRMED


async def _call(hass: HomeAssistant, service: str, **data):
    return await hass.services.async_call(
        DOMAIN, service, data, blocking=True, return_response=True
    )


async def _totals(hass: HomeAssistant, entry) -> dict:
    return (await _call(hass, "get_sessions", config_entry_id=entry.entry_id))["totals"]


def _office(store):
    return next(r for r in store.sessions if r.session.location_id == LOCATION_ID)


def _other(store):
    return next(r for r in store.sessions if r.session.location_id == "other")


async def test_dry_run_lists_and_stores_nothing(hass: HomeAssistant, zone, freezer) -> None:
    """Office 7 kW over 5 kW: implausible; away 7 kW under the 250 kW of "other": plausible."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    result = await _dry_run(hass, entry, vehicle, max_kw=5)
    office, away = result["sessions"]
    assert IMPLAUSIBLE in office["flags"]
    assert IMPLAUSIBLE not in away["flags"]
    assert office["avg_kw"] == pytest.approx(7, abs=0.2)
    assert (office["max_kw"], away["max_kw"]) == (5, 250)
    totals = result["totals"]
    assert (totals["implausible_new"], totals["implausible_existing"]) == (1, 0)
    assert totals["counted_energy_kwh"] == pytest.approx(3.5, abs=0.05)
    (listed,) = result["implausible"]
    assert listed["session_id"] == office["session_id"]
    assert listed["existing"] is False
    assert entry.runtime_data.store.sessions == []


async def test_real_import_then_accept(hass: HomeAssistant, zone, freezer) -> None:
    """Out of statistics, month sensors and totals; accept brings it back for good."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    store = entry.runtime_data.store
    await _dry_run(hass, entry, vehicle, dry_run=False, max_kw=5)
    office = _office(store)
    assert IMPLAUSIBLE in office.session.flags
    assert await _rows(hass, LOCATION_STAT) == []  # its only session does not count
    vehicle_kwh = sum(r[1] for r in await _rows(hass, VEHICLE_STAT))
    assert vehicle_kwh == pytest.approx(3.5, abs=0.05)  # the away session only
    assert _month(hass)[2] == 0
    assert _vehicle(hass)[0] == pytest.approx(3.5, abs=0.05)  # vehicle total: away only
    totals = await _totals(hass, entry)
    assert totals["sessions"] == 1
    assert totals["energy_kwh"] == pytest.approx(3.5, abs=0.05)
    (note,) = _imported_notes(hass)
    assert "3.5 kWh counted" in note["message"]
    assert "Implausible (not counted): 1 new, 0 already stored." in note["message"]

    sid = office.session.session_id
    row = (await _call(hass, "accept_session", config_entry_id=entry.entry_id, session_id=sid))[
        "session"
    ]
    assert "confirmed" in row["flags"]
    assert "implausible" not in row["flags"]
    assert sum(r[1] for r in await _rows(hass, LOCATION_STAT)) == pytest.approx(7, abs=0.05)
    assert _month(hass)[2] == 1
    assert _vehicle(hass)[0] == pytest.approx(10.5, abs=0.05)  # accepted: counts, no car sample
    assert (await _totals(hass, entry))["sessions"] == 2

    again = await _dry_run(hass, entry, vehicle, dry_run=False, max_kw=5)
    assert again["totals"]["duplicates"] == 2
    assert again["implausible"] == []  # confirmed: never flagged again
    assert not any(IMPLAUSIBLE in i["flags"] for i in again["sessions"])  # rows too
    assert office.session.flags & {IMPLAUSIBLE, CONFIRMED} == {CONFIRMED}


async def test_stored_duplicates_are_checked(hass: HomeAssistant, zone, freezer) -> None:
    """Stored before the check: listed as existing; a dry run changes nothing; manual never."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    store = entry.runtime_data.store
    await _dry_run(hass, entry, vehicle, dry_run=False)  # defaults: nothing flagged
    office, away = _office(store), _other(store)
    away.session.flags.add(SessionFlag.MANUAL)  # stands for a manual session in that slot
    assert not any(IMPLAUSIBLE in r.session.flags for r in store.sessions)
    assert await _rows(hass, LOCATION_STAT)

    dry = await _dry_run(hass, entry, vehicle, max_kw=5, max_kw_other=5)
    (listed,) = dry["implausible"]
    assert (listed["session_id"], listed["existing"]) == (office.session.session_id, True)
    assert (dry["totals"]["implausible_new"], dry["totals"]["implausible_existing"]) == (0, 1)
    rows = {i["duplicate_of"]: i["flags"] for i in dry["sessions"]}
    assert IMPLAUSIBLE in rows[office.session.session_id]  # gets it in this import
    assert IMPLAUSIBLE not in rows[away.session.session_id]  # manual: stays unflagged
    assert IMPLAUSIBLE not in office.session.flags

    await _dry_run(hass, entry, vehicle, dry_run=False, max_kw=5, max_kw_other=5)
    assert IMPLAUSIBLE in office.session.flags
    assert IMPLAUSIBLE not in away.session.flags  # manual: typed by the user
    assert await _rows(hass, LOCATION_STAT) == []  # its hours are cleared, not kept
    assert _month(hass)[2] == 0

    third = await _dry_run(hass, entry, vehicle, max_kw=5)
    assert third["implausible"] == []  # already flagged: not listed again


@pytest.mark.parametrize("error", [OSError("disk full"), asyncio.CancelledError()])
async def test_stored_flags_undone_when_save_fails(
    hass: HomeAssistant, zone, freezer, error
) -> None:
    """A write during the save sees the flag; the undo rebuilds the series without it."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    runtime = entry.runtime_data
    store = runtime.store
    await _dry_run(hass, entry, vehicle, dry_run=False)
    series = await _rows(hass, VEHICLE_STAT), await _rows(hass, LOCATION_STAT)

    async def fail() -> None:
        backfill.async_write(runtime)  # stands for a live session that ends meanwhile
        raise error

    real_save, store.async_save = store.async_save, fail
    with pytest.raises(type(error)):
        await _dry_run(hass, entry, vehicle, dry_run=False, max_kw=5)
    store.async_save = real_save  # the unload at teardown saves
    assert not any(IMPLAUSIBLE in r.session.flags for r in store.sessions)
    assert (await _rows(hass, VEHICLE_STAT), await _rows(hass, LOCATION_STAT)) == series


async def test_accept_refusals(hass: HomeAssistant, zone, freezer) -> None:
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    store = entry.runtime_data.store
    await _dry_run(hass, entry, vehicle, dry_run=False, max_kw=5)
    office, away = _office(store).session.session_id, _other(store).session.session_id
    for sid, key in (("nope", "session_not_found"), (away, "session_not_implausible")):
        with pytest.raises(ServiceValidationError) as err:
            await _call(hass, "accept_session", config_entry_id=entry.entry_id, session_id=sid)
        assert err.value.translation_key == key
    async with entry.runtime_data.import_lock:
        with pytest.raises(ServiceValidationError) as err:
            await _call(hass, "accept_session", config_entry_id=entry.entry_id, session_id=office)
    assert err.value.translation_key == "import_in_progress"
    assert IMPLAUSIBLE in _office(store).session.flags


@pytest.mark.parametrize("error", [OSError("disk full"), asyncio.CancelledError()])
async def test_accept_save_fails(hass: HomeAssistant, zone, freezer, error) -> None:
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    store = entry.runtime_data.store
    await _dry_run(hass, entry, vehicle, dry_run=False, max_kw=5)
    office = _office(store)

    async def fail() -> None:
        backfill.async_write(entry.runtime_data)  # a live session ends meanwhile: sees it accepted
        raise error

    series = await _rows(hass, VEHICLE_STAT), await _rows(hass, LOCATION_STAT)
    real_save, store.async_save = store.async_save, fail
    with pytest.raises(type(error)):
        await _call(
            hass,
            "accept_session",
            config_entry_id=entry.entry_id,
            session_id=office.session.session_id,
        )
    store.async_save = real_save
    assert office.session.flags & {IMPLAUSIBLE, CONFIRMED} == {IMPLAUSIBLE}
    assert (await _rows(hass, VEHICLE_STAT), await _rows(hass, LOCATION_STAT)) == series
    assert series[1] == []


async def test_new_sessions_undone_when_save_fails(hass: HomeAssistant, zone, freezer) -> None:
    """A write during the save put the new sessions' hours in: the undo clears them again."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    runtime = entry.runtime_data
    store = runtime.store

    async def fail() -> None:
        backfill.async_write(runtime)
        assert await _rows(hass, VEHICLE_STAT)  # the counted away session is in
        raise asyncio.CancelledError

    real_save, store.async_save = store.async_save, fail
    with pytest.raises(asyncio.CancelledError):
        await _dry_run(hass, entry, vehicle, dry_run=False, max_kw=5)
    store.async_save = real_save
    assert store.sessions == []
    assert await _rows(hass, VEHICLE_STAT) == []
