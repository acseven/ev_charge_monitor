"""get_monthly_totals (plan v0.3, 3.1, N2): start-family series, read from the recorder."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from sqlalchemy.exc import SQLAlchemyError

from custom_components.ev_charge_monitor import backfill
from custom_components.ev_charge_monitor import services as services_module
from custom_components.ev_charge_monitor.const import DOMAIN
from custom_components.ev_charge_monitor.engine.models import (
    CostBreakdown,
    CostLine,
    Session,
    SessionFlag,
)
from custom_components.ev_charge_monitor.store import StoredSession

from .conftest import LOCATION_ID, VEHICLE_DATA, VEHICLE_ID, make_entry, set_car

VEHICLE2_ID = "vehicle2"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=dt_util.UTC)
LISBON = "Europe/Lisbon"


def _two_vehicles():
    """The fixture entry plus a second vehicle (same location)."""
    entry = make_entry()
    data = [
        ConfigSubentryData(
            subentry_id=sid,
            subentry_type=s.subentry_type,
            title=s.title,
            data=s.data,
            unique_id=None,
        )
        for sid, s in entry.subentries.items()
    ]
    data.append(
        ConfigSubentryData(
            subentry_id=VEHICLE2_ID,
            subentry_type="vehicle",
            title="Car 2",
            data=VEHICLE_DATA,
            unique_id=None,
        )
    )
    return type(entry)(
        domain=DOMAIN, title=entry.title, data={}, options=entry.options, subentries_data=data
    )


async def _setup(hass: HomeAssistant, freezer, entry=None, tz: str = LISBON):
    await hass.config.async_set_time_zone(tz)
    freezer.move_to(NOW)
    set_car(hass, power=0, status="Idle", soc=50)
    entry = entry or make_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await _settle(hass)
    return entry


async def _settle(hass: HomeAssistant) -> None:
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)


def _rec(
    start: datetime,
    kwh: str,
    cost: str | None,
    *,
    vehicle: str = VEHICLE_ID,
    location: str | None = LOCATION_ID,
    hours: float = 2,
    flags: tuple[SessionFlag, ...] = (),
) -> StoredSession:
    s = Session(start=start, end=start + timedelta(hours=hours), energy_kwh=Decimal(kwh))
    s.location_id = location
    if cost is not None:
        s.cost = CostBreakdown((CostLine("energy", "Energy", Decimal(cost)),))
    s.flags.update({SessionFlag.IMPORTED, *flags})
    return StoredSession(vehicle, s)


async def _store(hass: HomeAssistant, entry, *recs: StoredSession) -> None:
    runtime = entry.runtime_data
    for rec in recs:
        runtime.store.add_session(rec, save=False)
    backfill.async_write(runtime)
    runtime.async_notify()
    await _settle(hass)


async def _totals(hass: HomeAssistant, entry, **data) -> dict:
    await _settle(hass)
    return await hass.services.async_call(
        DOMAIN,
        "get_monthly_totals",
        {"config_entry_id": entry.entry_id} | data,
        blocking=True,
        return_response=True,
    )


def _month(response: dict, key: str) -> dict:
    (month,) = [m for m in response["months"] if m["month"] == key]
    return month


def _by_location(month: dict) -> dict[str, tuple]:
    return {
        loc["location_id"]: (loc["sessions"], loc["energy_kwh"], loc["cost"])
        for loc in month["locations"]
    }


async def _hourly(hass: HomeAssistant, stat: str) -> list[tuple[datetime, float]]:
    await _settle(hass)
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        NOW - timedelta(days=400),
        None,
        {stat},
        "hour",
        None,
        {"state"},
    )
    return [(dt_util.utc_from_timestamp(r["start"]), r["state"]) for r in stats.get(stat, [])]


def _id(quantity: str, location: str = LOCATION_ID, vehicle: str = VEHICLE_ID) -> str:
    return backfill.start_id(vehicle, location, quantity)


async def test_row_at_start_hour_full_values(hass: HomeAssistant, zone, freezer) -> None:
    """One row per series at the start hour: full energy (3 decimals), full cost, 1."""
    entry = await _setup(hass, freezer)
    start = datetime(2026, 12, 3, 10, 40, tzinfo=dt_util.UTC)
    await _store(hass, entry, _rec(start, "12.3456", "2.47", hours=3))
    hour = datetime(2026, 12, 3, 10, tzinfo=dt_util.UTC)
    assert await _hourly(hass, _id("energy")) == [(hour, pytest.approx(12.346))]
    assert await _hourly(hass, _id("cost")) == [(hour, pytest.approx(2.47))]
    assert await _hourly(hass, _id("sessions")) == [(hour, 1)]
    response = await _totals(hass, entry)
    assert response["currency"] == hass.config.currency
    dec = _month(response, "2026-12")
    assert (dec["sessions"], dec["energy_kwh"], dec["cost"]) == (1, 12.346, 2.47)
    assert dec["locations"] == [
        {
            "location_id": LOCATION_ID,
            "location": "Office",
            "sessions": 1,
            "energy_kwh": 12.346,
            "cost": 2.47,
        }
    ]


async def test_across_month_end_counts_in_start_month(hass: HomeAssistant, zone, freezer) -> None:
    entry = await _setup(hass, freezer)
    start = datetime(2026, 11, 30, 22, 30, tzinfo=dt_util.UTC)  # Lisbon: 30 Nov 22:30
    await _store(hass, entry, _rec(start, "20", "4.00", hours=4))
    response = await _totals(hass, entry)
    assert _month(response, "2026-11")["energy_kwh"] == 20
    assert _month(response, "2026-12")["energy_kwh"] == 0
    assert _month(response, "2026-12")["locations"] == []


async def test_current_month_equals_sensors(hass: HomeAssistant, zone, freezer) -> None:
    """Fixed fixture: the action's current month = the month sensors (location and vehicle)."""
    entry = await _setup(hass, freezer)
    day = datetime(2026, 12, 1, 0, 30, tzinfo=dt_util.UTC)
    await _store(
        hass,
        entry,
        _rec(day, "10.5", "1.68"),
        _rec(day + timedelta(days=2), "7.25", "1.16"),
        _rec(day + timedelta(days=4), "3", "1.35", location="other"),
        _rec(day + timedelta(days=5), "2", None, location="unknown"),
        _rec(day - timedelta(days=3), "99", "9.99"),  # November: not in the sensors
    )
    registry = er.async_get(hass)

    def state(key: str) -> float:
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, key)
        return float(hass.states.get(entity_id).state)

    dec = _month(await _totals(hass, entry), "2026-12")
    loc = _by_location(dec)[LOCATION_ID]
    assert loc[0] == state(f"{LOCATION_ID}_location_month_sessions") == 2
    assert loc[1] == pytest.approx(state(f"{LOCATION_ID}_location_month_energy"))
    assert loc[2] == pytest.approx(state(f"{LOCATION_ID}_location_month_cost"))
    assert dec["energy_kwh"] == pytest.approx(state(f"{VEHICLE_ID}_month_energy")) == 22.75
    assert dec["cost"] == pytest.approx(state(f"{VEHICLE_ID}_month_cost")) == 4.19
    # other and unknown are listed, after the configured locations
    assert [x["location_id"] for x in dec["locations"]] == [LOCATION_ID, "other", "unknown"]
    assert _by_location(dec)["unknown"] == (1, 2, 0)


async def test_vehicle_filter_shared_location(hass: HomeAssistant, zone, freezer) -> None:
    entry = await _setup(hass, freezer, _two_vehicles())
    day = datetime(2026, 12, 2, 9, tzinfo=dt_util.UTC)
    await _store(
        hass,
        entry,
        _rec(day, "10", "1.60"),
        _rec(day + timedelta(hours=1), "6", "0.96", vehicle=VEHICLE2_ID),
    )
    devices = dr.async_get(hass)
    car2 = devices.async_get_device_by_identifier((DOMAIN, VEHICLE2_ID), entry.entry_id)
    both = _month(await _totals(hass, entry), "2026-12")
    only2 = _month(await _totals(hass, entry, vehicle=car2.id), "2026-12")
    assert _by_location(both)[LOCATION_ID] == (2, 16, 2.56)
    assert _by_location(only2)[LOCATION_ID] == (1, 6, 0.96)
    assert (only2["sessions"], only2["energy_kwh"], only2["cost"]) == (1, 6, 0.96)
    with pytest.raises(ServiceValidationError):
        await _totals(hass, entry, vehicle="not-a-device")


async def test_months_with_gaps_are_zeros(hass: HomeAssistant, zone, freezer) -> None:
    entry = await _setup(hass, freezer)
    await _store(
        hass,
        entry,
        _rec(datetime(2026, 2, 10, 9, tzinfo=dt_util.UTC), "5", "1.00"),
        _rec(datetime(2026, 9, 10, 9, tzinfo=dt_util.UTC), "8", "2.00"),
        _rec(datetime(2025, 12, 10, 9, tzinfo=dt_util.UTC), "50", "9.00"),  # 13 months ago
    )
    response = await _totals(hass, entry)
    assert [m["month"] for m in response["months"]] == [f"2026-{m:02}" for m in range(1, 13)]
    assert [m["energy_kwh"] for m in response["months"]] == [0, 5, 0, 0, 0, 0, 0, 0, 8, 0, 0, 0]
    jan = _month(response, "2026-01")
    assert (jan["sessions"], jan["cost"], jan["locations"]) == (0, 0, [])
    three = await _totals(hass, entry, months=3)
    assert [m["month"] for m in three["months"]] == ["2026-10", "2026-11", "2026-12"]
    longest = await _totals(hass, entry, months=36)
    assert len(longest["months"]) == 36
    assert _month(longest, "2025-12")["energy_kwh"] == 50


async def test_implausible_skipped_confirmed_counts(hass: HomeAssistant, zone, freezer) -> None:
    entry = await _setup(hass, freezer)
    rec = _rec(
        datetime(2026, 12, 4, 9, tzinfo=dt_util.UTC),
        "300",
        "40.00",
        hours=0.5,
        flags=(SessionFlag.IMPLAUSIBLE,),
    )
    await _store(hass, entry, rec)
    assert _month(await _totals(hass, entry), "2026-12")["sessions"] == 0
    await hass.services.async_call(
        DOMAIN,
        "accept_session",
        {"config_entry_id": entry.entry_id, "session_id": rec.session.session_id},
        blocking=True,
    )
    dec = _month(await _totals(hass, entry), "2026-12")
    assert (dec["sessions"], dec["energy_kwh"], dec["cost"]) == (1, 300, 40)


@pytest.mark.parametrize(
    ("tz", "start", "month"),
    [
        # local 00:10 on 1 Dec = 18:40 UTC; the hour 18:00 UTC is 23:30 on 30 Nov local
        ("Asia/Kolkata", datetime(2026, 11, 30, 18, 40, tzinfo=dt_util.UTC), "2026-12"),
        # local 00:20 on 1 Dec = 03:50 UTC; the hour 03:00 UTC is 23:30 on 30 Nov local
        ("America/St_Johns", datetime(2026, 12, 1, 3, 50, tzinfo=dt_util.UTC), "2026-12"),
        # local 23:50 on 30 Nov: stays in November
        ("Asia/Kolkata", datetime(2026, 11, 30, 18, 20, tzinfo=dt_util.UTC), "2026-11"),
    ],
)
async def test_half_hour_zone_month_start(
    hass: HomeAssistant, zone, freezer, tz, start, month
) -> None:
    entry = await _setup(hass, freezer, tz=tz)
    await _store(hass, entry, _rec(start, "4", "1.00"))
    response = await _totals(hass, entry)
    assert _month(response, month)["sessions"] == 1
    assert sum(m["sessions"] for m in response["months"]) == 1
    (row,) = await _hourly(hass, _id("sessions"))
    assert dt_util.as_local(row[0]).strftime("%Y-%m") == month


async def test_cost_edit_and_delete_change_series(hass: HomeAssistant, zone, freezer) -> None:
    entry = await _setup(hass, freezer)
    day = datetime(2026, 12, 2, 9, tzinfo=dt_util.UTC)
    first, second = _rec(day, "10", "1.60"), _rec(day + timedelta(minutes=20), "4", "0.64")
    await _store(hass, entry, first, second)  # same start hour: one row with both
    assert _by_location(_month(await _totals(hass, entry), "2026-12"))[LOCATION_ID] == (
        2,
        14,
        2.24,
    )
    await hass.services.async_call(
        DOMAIN,
        "set_session_cost",
        {"config_entry_id": entry.entry_id, "session_id": first.session.session_id, "cost": 3},
        blocking=True,
    )
    dec = _month(await _totals(hass, entry), "2026-12")
    assert dec["cost"] == 3.64
    await hass.services.async_call(
        DOMAIN,
        "delete_session",
        {
            "config_entry_id": entry.entry_id,
            "session_id": second.session.session_id,
            "dry_run": False,
        },
        blocking=True,
    )
    dec = _month(await _totals(hass, entry), "2026-12")
    assert (dec["sessions"], dec["energy_kwh"], dec["cost"]) == (1, 10, 3)
    await hass.services.async_call(
        DOMAIN,
        "delete_session",
        {
            "config_entry_id": entry.entry_id,
            "session_id": first.session.session_id,
            "dry_run": False,
        },
        blocking=True,
    )
    assert _month(await _totals(hass, entry), "2026-12")["locations"] == []
    assert await _hourly(hass, _id("energy")) == []


async def test_relocate_moves_the_row(hass: HomeAssistant, zone, freezer) -> None:
    """A session moved from unknown (match, import) leaves the unknown series."""
    entry = await _setup(hass, freezer)
    rec = _rec(datetime(2026, 12, 2, 9, tzinfo=dt_util.UTC), "10", "1.60", location="unknown")
    await _store(hass, entry, rec)
    runtime = entry.runtime_data
    runtime.relocate(rec, LOCATION_ID)
    backfill.async_write(runtime)
    dec = _month(await _totals(hass, entry), "2026-12")
    assert [x["location_id"] for x in dec["locations"]] == [LOCATION_ID]
    assert await _hourly(hass, _id("sessions", "unknown")) == []


async def test_deleted_series_rebuilt_at_start(hass: HomeAssistant, zone, freezer) -> None:
    entry = await _setup(hass, freezer)
    day = datetime(2026, 11, 20, 9, tzinfo=dt_util.UTC)
    await _store(hass, entry, _rec(day, "10", "1.60"), _rec(day + timedelta(days=15), "5", "0.80"))
    before = await _totals(hass, entry)
    ids = [_id(q) for q in backfill.START_QUANTITIES]
    get_instance(hass).async_clear_statistics(ids)  # the user deletes them (Developer tools)
    assert _month(await _totals(hass, entry), "2026-11")["energy_kwh"] == 0
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert await _totals(hass, entry) == before


async def test_session_at_removed_location(hass: HomeAssistant, zone, freezer) -> None:
    """It counts under its stored id, as in the vehicle month sensor; the name is the id."""
    entry = await _setup(hass, freezer)
    await _store(
        hass,
        entry,
        _rec(datetime(2026, 12, 2, 9, tzinfo=dt_util.UTC), "6", "1.00", location="location_gone"),
    )
    dec = _month(await _totals(hass, entry), "2026-12")
    assert dec["locations"] == [
        {
            "location_id": "location_gone",
            "location": "location_gone",
            "sessions": 1,
            "energy_kwh": 6,
            "cost": 1,
        }
    ]
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{VEHICLE_ID}_month_energy"
    )
    assert float(hass.states.get(entity_id).state) == dec["energy_kwh"]


@pytest.mark.parametrize("with_session", [True, False])
async def test_recorder_not_loaded(
    hass: HomeAssistant, zone, freezer, monkeypatch, with_session
) -> None:
    """No recorder: an error, also with no session (never zeros)."""
    entry = await _setup(hass, freezer)
    if with_session:
        await _store(hass, entry, _rec(datetime(2026, 12, 2, 9, tzinfo=dt_util.UTC), "6", "1"))

    def not_loaded(hass):
        raise KeyError("recorder")

    monkeypatch.setattr(services_module, "get_instance", not_loaded)
    with pytest.raises(ServiceValidationError) as err:
        await _totals(hass, entry)
    assert err.value.translation_key == "recorder_unavailable"


@pytest.mark.parametrize(
    ("error", "expected"),
    [(SQLAlchemyError("db"), ServiceValidationError), (ValueError("bug"), ValueError)],
)
async def test_query_failure(
    hass: HomeAssistant, zone, freezer, monkeypatch, error, expected
) -> None:
    """A recorder error is recorder_unavailable; a programming error is not hidden."""
    entry = await _setup(hass, freezer)
    await _store(hass, entry, _rec(datetime(2026, 12, 2, 9, tzinfo=dt_util.UTC), "6", "1"))

    def failing(*args):
        raise error

    monkeypatch.setattr(services_module, "statistics_during_period", failing)
    with pytest.raises(expected):
        await _totals(hass, entry)


async def test_zone_change_rebuild_no_double(hass: HomeAssistant, zone, freezer) -> None:
    """The row hour depends on the zone; the rebuild at start clears the old row."""
    entry = await _setup(hass, freezer, tz="Asia/Kolkata")
    # local 00:10 on 1 Dec: row at 19:00 UTC (the 18:00 floor is in November locally)
    await _store(hass, entry, _rec(datetime(2026, 11, 30, 18, 40, tzinfo=dt_util.UTC), "4", "1"))
    assert [h for h, _ in await _hourly(hass, _id("sessions"))] == [
        datetime(2026, 11, 30, 19, tzinfo=dt_util.UTC)
    ]
    await hass.config.async_set_time_zone(LISBON)  # 18:40 UTC: Lisbon November, row at 18:00
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert [h for h, _ in await _hourly(hass, _id("sessions"))] == [
        datetime(2026, 11, 30, 18, tzinfo=dt_util.UTC)
    ]
    response = await _totals(hass, entry)
    assert sum(m["sessions"] for m in response["months"]) == 1
    assert _month(response, "2026-11")["energy_kwh"] == 4


async def test_unknown_entry(hass: HomeAssistant, zone, freezer) -> None:
    await _setup(hass, freezer)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "get_monthly_totals",
            {"config_entry_id": "no_such_entry"},
            blocking=True,
            return_response=True,
        )


async def test_no_sessions_all_zero(hass: HomeAssistant, zone, freezer) -> None:
    entry = await _setup(hass, freezer)
    response = await _totals(hass, entry, months=2)
    assert response["months"] == [
        {"month": m, "sessions": 0, "energy_kwh": 0, "cost": 0, "locations": []}
        for m in ("2026-11", "2026-12")
    ]
