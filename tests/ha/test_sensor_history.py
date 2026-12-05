"""R29: the vehicle total and month sensors get their history in their own statistics."""

from __future__ import annotations

from datetime import datetime, timedelta
from itertools import pairwise

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from custom_components.ev_charge_monitor import backfill
from custom_components.ev_charge_monitor.const import DOMAIN

from .conftest import VEHICLE_ID, make_entry
from .test_add_session import _add, _setup
from .test_set_session_cost import _set

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=dt_util.UTC)


async def _history(hass: HomeAssistant, key: str) -> list[dict]:
    """The sensor's own hourly statistics (state, sum, last_reset), from long ago."""
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{VEHICLE_ID}_{key}")
    assert entity_id
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        NOW - timedelta(days=90),
        None,
        {entity_id},
        "hour",
        None,
        {"state", "sum", "last_reset"},
    )
    return stats.get(entity_id, [])


async def _two_months(hass: HomeAssistant, zone, freezer):
    """A 20 kWh session in October (40 h x 0.16 = 3.20 each), one in November."""
    entry = make_entry()
    vehicle = await _setup(hass, freezer, entry)
    old = await _add(hass, entry, vehicle, 24 * 40, location="Office")
    await _add(hass, entry, vehicle, 24 * 2, location="Office")
    return entry, old["session"]["session_id"]


async def test_totals_and_month_since_first_session(hass: HomeAssistant, zone, freezer) -> None:
    await _two_months(hass, zone, freezer)
    total, month = await _history(hass, "total_energy"), await _history(hass, "month_energy")
    first = NOW - timedelta(days=40)
    assert dt_util.utc_from_timestamp(total[0]["start"]) == first  # October: before any recording
    assert total[-1]["state"] == total[-1]["sum"] == pytest.approx(40, abs=0.01)
    assert dt_util.utc_from_timestamp(total[-1]["start"]) == NOW - timedelta(hours=1)
    mid = next(r for r in total if r["start"] == (NOW - timedelta(days=30)).timestamp())
    assert mid["state"] == pytest.approx(20, abs=0.01)  # flat between sessions
    # the month sensor restarts on the 1st (local month) and sums like the total
    assert month[-1]["state"] == pytest.approx(20, abs=0.01)
    assert month[-1]["sum"] == pytest.approx(40, abs=0.01)
    resets = [
        i for i in range(1, len(month)) if month[i]["last_reset"] != month[i - 1]["last_reset"]
    ]
    first_nov = month[resets[0]]  # the local 1st: the month restarts, the sum keeps counting
    assert month[resets[0] - 1]["state"] == pytest.approx(20, abs=0.01)  # the last of October
    assert first_nov["state"] == 0
    assert first_nov["sum"] == pytest.approx(20, abs=0.01)
    for rows in (total, month):  # no jump: each step of the sum is the energy of that hour
        assert all(b["sum"] >= a["sum"] - 1e-6 for a, b in pairwise(rows))


async def test_cost_history(hass: HomeAssistant, zone, freezer) -> None:
    await _two_months(hass, zone, freezer)
    total = await _history(hass, "total_cost")
    assert total[-1]["sum"] == pytest.approx(6.4, abs=0.01)
    assert (await _history(hass, "month_cost"))[-1]["state"] == pytest.approx(3.2, abs=0.01)


async def test_reimport_does_not_double(hass: HomeAssistant, zone, freezer) -> None:
    entry, _ = await _two_months(hass, zone, freezer)
    before = {k: await _history(hass, k) for k in ("total_energy", "month_cost")}
    backfill.async_write(entry.runtime_data)
    backfill.async_write(entry.runtime_data)
    for key, rows in before.items():
        assert await _history(hass, key) == rows


async def test_corrected_cost_reaches_history(hass: HomeAssistant, zone, freezer) -> None:
    entry, october = await _two_months(hass, zone, freezer)
    await _set(hass, entry, october, 10)
    await hass.async_block_till_done()
    total = await _history(hass, "total_cost")
    assert total[0]["sum"] == pytest.approx(10, abs=0.01)  # the old session now costs 10
    assert total[-1]["sum"] == pytest.approx(13.2, abs=0.01)
    again = await _set(hass, entry, october, 4)  # a later correction updates it again
    assert again["session"]["cost"] == 4
    await hass.async_block_till_done()
    assert (await _history(hass, "total_cost"))[-1]["sum"] == pytest.approx(7.2, abs=0.01)
