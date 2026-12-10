"""Statistics backfill (plan 02, slice 5, section 6.1): external series from the Store."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import (
    statistics_during_period,
    valid_statistic_id,
)
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from custom_components.ev_charge_monitor import backfill
from custom_components.ev_charge_monitor.backfill import KWH
from custom_components.ev_charge_monitor.engine.models import CostBreakdown, CostLine, Session
from custom_components.ev_charge_monitor.store import StoredSession

from .conftest import LOCATION_ID, VEHICLE_ID, charge, set_car
from .test_add_session import _add
from .test_import import DAY1, _dry_run, _history, _setup

VEHICLE_STAT = f"ev_charge_monitor:vehicle_{VEHICLE_ID}_energy"
LOCATION_STAT = f"ev_charge_monitor:location_{LOCATION_ID}_energy"
VEHICLE_COST = f"ev_charge_monitor:vehicle_{VEHICLE_ID}_cost"
LOCATION_COST = f"ev_charge_monitor:location_{LOCATION_ID}_cost"
ALL_STATS = {VEHICLE_STAT, LOCATION_STAT, VEHICLE_COST, LOCATION_COST}


async def _rows(hass: HomeAssistant, stat: str) -> list[tuple[datetime, float, float]]:
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        DAY1 - timedelta(days=1),
        None,
        {stat},
        "hour",
        None,
        {"state", "sum"},
    )
    return [
        (dt_util.utc_from_timestamp(r["start"]), r["state"], r["sum"]) for r in stats.get(stat, [])
    ]


def _continuous(rows) -> None:
    """Each step of the sum is the energy of that hour: no jump."""
    total = 0.0
    for _, state, total_after in rows:
        total += state
        assert total_after == pytest.approx(total, abs=1e-6)


@pytest.fixture
def written(monkeypatch) -> list[str]:
    """Statistic ids passed to the external writer (the only writer used)."""
    ids: list[str] = []
    real = backfill.async_add_external_statistics

    def spy(hass, metadata, rows):
        if ":start_" in metadata["statistic_id"]:  # N2 family: test_monthly_totals.py
            real(hass, metadata, rows)
            return
        ids.append(metadata["statistic_id"])
        assert metadata["source"] == "ev_charge_monitor"
        units = ("kWh", "energy") if metadata["statistic_id"].endswith("_energy") else ("EUR", None)
        assert (metadata["unit_of_measurement"], metadata["unit_class"]) == units
        real(hass, metadata, rows)

    monkeypatch.setattr(backfill, "async_add_external_statistics", spy)
    return ids


async def test_import_series_idempotent_then_live_appends(
    hass: HomeAssistant, zone, freezer, written
) -> None:
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    await _dry_run(hass, entry, vehicle)
    assert written == []  # a dry run writes nothing

    await _dry_run(hass, entry, vehicle, dry_run=False)
    rows = await _rows(hass, VEHICLE_STAT)
    assert [r[0] for r in rows] == [
        DAY1,
        DAY1 + timedelta(hours=1),
        DAY1 + timedelta(days=2),
    ]
    assert rows[-1][2] == pytest.approx(10.5, abs=0.05)
    _continuous(rows)
    location = await _rows(hass, LOCATION_STAT)
    assert len(location) == 2  # the away session is "other": no series
    assert location[-1][2] == pytest.approx(7, abs=0.05)
    assert set(written) == ALL_STATS

    await _dry_run(hass, entry, vehicle, dry_run=False)  # nothing new: same rows
    assert await _rows(hass, VEHICLE_STAT) == rows

    # A live session continues the series with no jump; it stores its hours.
    set_car(hass, power=0, status="Idle", soc=50)
    await hass.async_block_till_done()
    await charge(hass, freezer)
    store = entry.runtime_data.store
    live = store.sessions[-1]
    assert live.hours
    energy = live.session.energy_kwh
    assert sum(Decimal(v) for v in live.hours.values()) == energy.quantize(KWH)
    after = await _rows(hass, VEHICLE_STAT)
    assert after[: len(rows)] == rows
    assert after[-1][2] == pytest.approx(10.5 + float(energy), abs=0.05)
    _continuous(after)
    assert (await _rows(hass, LOCATION_STAT))[-1][2] == pytest.approx(7 + float(energy), abs=0.05)
    assert set(written) == ALL_STATS  # never a live sensor's statistic


async def test_manual_session_hours_and_series(hass: HomeAssistant, zone, freezer) -> None:
    """add_session stores the even spread as hours and rebuilds the series."""
    entry, vehicle = await _setup(hass, freezer)
    await _add(hass, entry, vehicle, 5, location="Office")  # 5 h ago, 1 h
    (rec,) = entry.runtime_data.store.sessions
    assert rec.hours
    assert sum(Decimal(v) for v in rec.hours.values()) == rec.session.energy_kwh.quantize(KWH)
    rows = await _rows(hass, VEHICLE_STAT)
    assert rows[-1][2] == pytest.approx(float(rec.session.energy_kwh), abs=0.002)
    assert len(await _rows(hass, LOCATION_STAT)) == len(rows)


async def test_entry_removal_clears_series(hass: HomeAssistant, zone, freezer) -> None:
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    await _dry_run(hass, entry, vehicle, dry_run=False)
    assert await _rows(hass, VEHICLE_STAT)
    await hass.config_entries.async_remove(entry.entry_id)
    assert await _rows(hass, VEHICLE_STAT) == []
    assert await _rows(hass, LOCATION_STAT) == []


def test_statistic_id_generic_and_valid() -> None:
    """Subentry id only (no title), lowered: the recorder takes [a-z0-9_] only."""
    stat = backfill.statistic_id("vehicle", "01JDXK7Q3ZB8W5")
    assert stat == "ev_charge_monitor:vehicle_01jdxk7q3zb8w5_energy"
    assert valid_statistic_id(stat)


async def test_setup_rebuilds_old_live_sessions(hass: HomeAssistant, zone, freezer) -> None:
    """A live session stored before slice 5 (no hours) joins the series at setup, once each."""
    entry, _ = await _setup(hass, freezer)
    old = Session(start=DAY1, end=DAY1 + timedelta(hours=2), energy_kwh=Decimal(10))
    old.location_id = LOCATION_ID
    entry.runtime_data.store.add_session(StoredSession(VEHICLE_ID, old), save=False)
    assert await _rows(hass, VEHICLE_STAT) == []
    assert await hass.config_entries.async_reload(entry.entry_id)
    rows = await _rows(hass, VEHICLE_STAT)
    assert [(r[1], r[2]) for r in rows] == [(5, 5), (5, 10)]
    assert len(await _rows(hass, LOCATION_STAT)) == 2
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert await _rows(hass, VEHICLE_STAT) == rows  # idempotent


async def test_subentry_removal_clears_its_series(hass: HomeAssistant, zone, freezer) -> None:
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    await _dry_run(hass, entry, vehicle, dry_run=False)
    vehicle_rows = await _rows(hass, VEHICLE_STAT)
    assert await _rows(hass, LOCATION_STAT)
    assert hass.config_entries.async_remove_subentry(entry, LOCATION_ID)
    assert await _rows(hass, LOCATION_STAT) == []
    assert await _rows(hass, VEHICLE_STAT) == vehicle_rows  # the vehicle keeps its series


async def test_removal_clears_series_of_subentry_removed_while_disabled(
    hass: HomeAssistant, zone, freezer
) -> None:
    """The Store keeps every id written: entry removal clears an orphan series too."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    await _dry_run(hass, entry, vehicle, dry_run=False)
    assert await _rows(hass, LOCATION_STAT)
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert hass.config_entries.async_remove_subentry(entry, LOCATION_ID)  # no listener: not loaded
    await hass.async_block_till_done()
    assert await _rows(hass, LOCATION_STAT)
    await hass.config_entries.async_remove(entry.entry_id)
    assert await _rows(hass, LOCATION_STAT) == []
    assert await _rows(hass, VEHICLE_STAT) == []


async def test_live_end_failed_save_writes_no_rows(hass: HomeAssistant, zone, freezer) -> None:
    """At ENDED the rows are written only after the Store save succeeds."""
    entry, _ = await _setup(hass, freezer)
    store = entry.runtime_data.store

    async def fail() -> None:
        raise OSError("disk full")

    real_save, store.async_save = store.async_save, fail
    await charge(hass, freezer)
    assert store.sessions  # in memory, not on disk
    assert await _rows(hass, VEHICLE_STAT) == []
    store.async_save = real_save  # the unload at teardown saves


async def test_cost_series_sum_to_session_costs(hass: HomeAssistant, zone, freezer) -> None:
    """Cost rows follow the energy rows (same hours, cost per kWh) and add up to the costs."""
    entry, vehicle = await _setup(hass, freezer)
    await _add(hass, entry, vehicle, 8.5, location="Office", energy_kwh=10.3333)  # 2 hours
    await _add(hass, entry, vehicle, 3, location="Office", energy_kwh=7)
    costs = [rec.session.cost.total for rec in entry.runtime_data.store.sessions]
    for energy_id, cost_id in ((VEHICLE_STAT, VEHICLE_COST), (LOCATION_STAT, LOCATION_COST)):
        energy, cost = await _rows(hass, energy_id), await _rows(hass, cost_id)
        assert [r[0] for r in cost] == [r[0] for r in energy]
        assert len(cost) == 3
        assert cost[-1][2] == pytest.approx(float(sum(costs)), abs=1e-6)
        for (_, kwh, _), (_, eur, _) in zip(energy, cost, strict=True):
            assert eur == pytest.approx(kwh * 0.16, abs=1e-3)
        _continuous(cost)


def test_cost_hours_without_cost_or_energy() -> None:
    """No cost: every hour 0. No energy: the whole cost in the first hour."""
    hours = {"h1": "1.500", "h2": "0.500"}
    session = Session(start=DAY1, end=DAY1, energy_kwh=Decimal(2))
    assert backfill.session_cost_hours(session, hours) == {"h1": 0, "h2": 0}
    session.cost = CostBreakdown((CostLine("energy", "Energy", Decimal("1.00")),))
    assert backfill.session_cost_hours(session, hours) == {
        "h1": Decimal("0.75"),
        "h2": Decimal("0.25"),
    }
    zero = {"h1": "0.000", "h2": "0.000"}
    assert backfill.session_cost_hours(session, zero) == {"h1": Decimal("1.00"), "h2": 0}
