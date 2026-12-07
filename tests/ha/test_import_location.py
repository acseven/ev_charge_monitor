"""A fixed location per import period; import and match move imported "unknown" sessions."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from custom_components.ev_charge_monitor import backfill
from custom_components.ev_charge_monitor.engine.meter import ReadingKind
from custom_components.ev_charge_monitor.engine.models import SessionFlag

from .conftest import LOCATION_ID, TARIFF_ID
from .test_add_session import _month
from .test_backfill import LOCATION_STAT, VEHICLE_STAT, _rows
from .test_import import DAY1, PERIOD, _dry_run, _history, _setup
from .test_match import _reading, _session
from .test_meter import _call, _device
from .test_meter import _setup as _meter_setup
from .test_period_tariff import BI_DAILY

H, M, D = timedelta(hours=1), timedelta(minutes=1), timedelta(days=1)
NO_TRACKER = {k: v for k, v in PERIOD.items() if k != "tracker_entity"}


def _at(location: str | None = None, **kw) -> list[dict]:
    return [NO_TRACKER | ({} if location is None else {"location": location}) | kw]


async def test_period_location_wins(hass: HomeAssistant, zone, freezer) -> None:
    """Both sessions (one away in the tracker history) take the period location and its limit."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    result = await _dry_run(hass, entry, vehicle, periods=_at(LOCATION_ID), max_kw=5)
    assert [s["location_id"] for s in result["sessions"]] == [LOCATION_ID, LOCATION_ID]
    assert all(s["cost"] is not None for s in result["sessions"])
    assert all(SessionFlag.PRICE_TODAY in s["flags"] for s in result["sessions"])
    assert [s["max_kw"] for s in result["sessions"]] == [5, 5]  # not the 250 of "other"
    assert result["totals"]["implausible_new"] == 2
    assert result["periods"][0]["location"] == LOCATION_ID


async def test_period_location_errors(hass: HomeAssistant, zone, freezer) -> None:
    entry, vehicle = await _setup(hass, freezer)
    with pytest.raises(vol.Invalid):  # a location or a tracker, never both
        await _dry_run(hass, entry, vehicle, periods=[PERIOD | {"location": LOCATION_ID}])
    with pytest.raises(ServiceValidationError):
        await _dry_run(hass, entry, vehicle, periods=_at("nowhere"))


async def test_each_period_its_own_location(hass: HomeAssistant, zone, freezer) -> None:
    """Tracker in the first period, a given location in the second."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    switch = DAY1 + D
    periods = [PERIOD | {"to": switch}, *_at("other", **{"from": switch})]
    result = await _dry_run(hass, entry, vehicle, periods=periods)
    assert [s["location_id"] for s in result["sessions"]] == [LOCATION_ID, "other"]
    assert [p["location"] for p in result["periods"]] == [None, "other"]


@pytest.mark.parametrize("kept", ["manual", "other"])
async def test_reimport_moves_stored_unknown(hass: HomeAssistant, zone, freezer, kept) -> None:
    """Stored at "unknown": a period location moves it; a manual or "other" one stays."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    store = entry.runtime_data.store
    await _dry_run(hass, entry, vehicle, periods=_at(), dry_run=False)
    office, away = sorted(store.sessions, key=lambda r: r.session.start)
    assert {office.session.location_id, away.session.location_id} == {"unknown"}
    assert office.session.cost is None
    if kept == "manual":
        away.session.flags.add(SessionFlag.MANUAL)
    else:
        away.session.location_id = "other"
    assert await _rows(hass, LOCATION_STAT) == []

    dry = await _dry_run(hass, entry, vehicle, periods=_at(LOCATION_ID), max_kw=5)
    sid = office.session.session_id
    assert dry["relocated"] == [
        {
            "session_id": sid,
            "start": office.session.start.isoformat(),
            "from": "unknown",
            "to": LOCATION_ID,
        }
    ]
    assert dry["totals"]["relocated"] == 1
    assert [f["session_id"] for f in dry["implausible"]] == [sid]  # checked at its new limit
    assert office.session.location_id == "unknown"  # a dry run changes nothing
    assert SessionFlag.IMPLAUSIBLE not in office.session.flags

    await _dry_run(hass, entry, vehicle, periods=_at(LOCATION_ID), dry_run=False)
    assert office.session.location_id == LOCATION_ID
    assert office.price_per_kwh is not None
    assert office.session.cost is not None
    assert SessionFlag.PRICE_TODAY in office.session.flags
    assert away.session.location_id == ("unknown" if kept == "manual" else "other")
    assert sum(r[1] for r in await _rows(hass, LOCATION_STAT)) == pytest.approx(7, abs=0.05)
    assert _month(hass)[2] == 1

    again = await _dry_run(hass, entry, vehicle, periods=_at(LOCATION_ID))
    assert again["relocated"] == []


@pytest.mark.parametrize(
    ("error", "tariff"),
    [
        (OSError("disk full"), None),
        (asyncio.CancelledError(), None),
        (OSError("disk full"), BI_DAILY),  # the tariff split is put back too
    ],
)
async def test_reimport_move_undone_when_save_fails(
    hass: HomeAssistant, zone, freezer, error, tariff
) -> None:
    """A write during the save saw the move; the undo puts the session and the series back."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    if tariff is not None:
        hass.config_entries.async_update_subentry(entry, entry.subentries[TARIFF_ID], data=tariff)
        await hass.async_block_till_done()
    runtime = entry.runtime_data
    store = runtime.store
    await _dry_run(hass, entry, vehicle, periods=_at(), dry_run=False)
    before = [r.to_dict() for r in store.sessions]
    series = await _rows(hass, VEHICLE_STAT), await _rows(hass, LOCATION_STAT)

    async def fail() -> None:
        backfill.async_write(runtime)  # a live session ends meanwhile
        assert await _rows(hass, LOCATION_STAT)
        raise error

    real_save, store.async_save = store.async_save, fail
    with pytest.raises(type(error)):
        await _dry_run(hass, entry, vehicle, periods=_at(LOCATION_ID), dry_run=False)
    store.async_save = real_save
    assert [r.to_dict() for r in store.sessions] == before
    assert (await _rows(hass, VEHICLE_STAT), await _rows(hass, LOCATION_STAT)) == series


async def test_reimport_moves_by_stored_start(hass: HomeAssistant, zone, freezer) -> None:
    """A stored session that starts before the located period stays; one inside it moves."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    store = entry.runtime_data.store
    await _dry_run(hass, entry, vehicle, periods=_at(), dry_run=False)
    office, away = sorted(store.sessions, key=lambda r: r.session.start)
    office.session.start = DAY1 - 20 * M  # still overlaps the replayed office session
    dry = await _dry_run(hass, entry, vehicle, periods=_at(LOCATION_ID, **{"from": DAY1}))
    assert [r["session_id"] for r in dry["relocated"]] == [away.session.session_id]


async def test_reimport_undo_keeps_changes_made_during_save(
    hass: HomeAssistant, zone, freezer
) -> None:
    """The undo takes back only this import: a change made during the save stays."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    store = entry.runtime_data.store
    await _dry_run(hass, entry, vehicle, periods=_at(), dry_run=False)
    office, away = sorted(store.sessions, key=lambda r: r.session.start)
    office.session.flags.add(SessionFlag.PRICE_TODAY)  # had it before: the undo keeps it

    async def fail() -> None:
        away.session.location_id = "other"  # edited meanwhile
        office.session.flags.add(SessionFlag.CONFIRMED)
        raise OSError("disk full")

    real_save, store.async_save = store.async_save, fail
    with pytest.raises(OSError, match="disk full"):
        await _dry_run(hass, entry, vehicle, periods=_at(LOCATION_ID), dry_run=False)
    store.async_save = real_save
    assert office.session.location_id == "unknown"
    assert office.session.cost is None
    assert {SessionFlag.CONFIRMED, SessionFlag.PRICE_TODAY} <= office.session.flags
    assert away.session.location_id == "other"
    assert away.session.cost is not None  # set by this import, kept with the edit
    assert SessionFlag.PRICE_TODAY in away.session.flags


def _unknown(store, start, hours: float, kwh: float, *flags: str, live: bool = False) -> str:
    sid = _session(store, start, hours, kwh, *flags, live=live)
    store.session(sid).session.location_id = "unknown"
    return sid


async def test_match_moves_unknown_session(hass: HomeAssistant, zone) -> None:
    """No candidate here: the unknown imported session links and moves; manual or live never."""
    entry = await _meter_setup(hass, zone)
    store = entry.runtime_data.store
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 5 * D
    sid = _unknown(store, b, 2, 10)
    manual = _unknown(store, b + D, 2, 10, SessionFlag.MANUAL)
    live = _unknown(store, b + 2 * D, 2, 10, live=True)
    r1 = _reading(store, "1000.0", b + 5 * M)
    r2 = _reading(store, "1010.0", b + 2 * H + 5 * M)
    r3 = _reading(store, "1010.0", b + D + 5 * M)
    r4 = _reading(store, "1020.0", b + 2 * D + 5 * M)
    far = _unknown(store, b + 3 * D, 2, 10)  # the meter gives 20 kWh: divergent
    r5 = _reading(store, "1030.0", b + 3 * D + 5 * M)
    r6 = _reading(store, "1050.0", b + 3 * D + 2 * H + 5 * M)
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}
    period = {"start": b - D, "end": b + 4 * D}

    dry = await _call(hass, "match_meter_readings", **base, **period)
    links = {i["reading_id"]: i["session_id"] for i in dry["linked"]}
    assert links == {r1: sid, r2: sid, r5: far, r6: far}
    items = {i["reading_id"]: i for i in dry["linked"]}
    assert items[r2]["check"]["status"] == "ok"  # car energy of the session that moves
    assert items[r6]["check"]["status"] == "pct_above"
    assert items[r6]["warnings"] == ["inconsistent_with_car"]
    assert all(i["relocate"] == {"from": "unknown", "to": LOCATION_ID} for i in dry["linked"])
    assert {i["reading_id"]: i["reason"] for i in dry["not_linked"]} == {
        r3: "no_candidate",
        r4: "no_candidate",
    }
    assert dry["counts"] == {"linked": 4, "not_linked": 2, "relocated": 2}
    assert store.session(sid).session.location_id == "unknown"

    real = await _call(hass, "match_meter_readings", **base, **period, dry_run=False)
    assert real["linked"] == dry["linked"]
    assert store.session(far).meter_mark == "divergent"
    rec = store.session(sid)
    assert rec.session.location_id == LOCATION_ID
    assert rec.price_per_kwh is not None
    assert rec.session.cost is not None
    assert rec.meter_mark == "verified"
    assert store.session(manual).session.location_id == "unknown"
    assert store.session(live).session.location_id == "unknown"
    assert sum(r[1] for r in await _rows(hass, LOCATION_STAT)) == pytest.approx(20, abs=0.05)
    assert store.reading(r1).kind is ReadingKind.START


async def test_match_prefers_session_here(hass: HomeAssistant, zone) -> None:
    """A session here and an unknown one near the same reading: it links here, nothing moves."""
    entry = await _meter_setup(hass, zone)
    store = entry.runtime_data.store
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 5 * D
    here = _session(store, b, 2, 10)
    unknown = _unknown(store, b + 30 * M, 2, 10)
    r1 = _reading(store, "1000.0", b + 5 * M)
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}

    real = await _call(hass, "match_meter_readings", **base, start=b - D, end=b + D, dry_run=False)
    assert [(i["reading_id"], i["session_id"]) for i in real["linked"]] == [(r1, here)]
    assert "relocate" not in real["linked"][0]
    assert store.session(unknown).session.location_id == "unknown"


async def test_match_unknown_same_candidate(hass: HomeAssistant, zone) -> None:
    """Two readings fall back to the start of one unknown session: same_candidate, no move."""
    entry = await _meter_setup(hass, zone)
    store = entry.runtime_data.store
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 5 * D
    sid = _unknown(store, b, 4, 10)
    _reading(store, "1000.0", b - 5 * M)
    _reading(store, "1000.1", b + 5 * M)
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}
    period = {"start": b - D, "end": b + D}

    dry = await _call(hass, "match_meter_readings", **base, **period)
    assert {i["reason"] for i in dry["not_linked"]} == {"same_candidate"}
    assert store.session(sid).session.location_id == "unknown"
