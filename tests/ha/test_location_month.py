"""Location month sensors: all sources this month, a charge in progress, no double count."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.components.sensor import SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.ev_charge_monitor.engine.meter import MeterMark, ReadingKind
from custom_components.ev_charge_monitor.runtime import month_start

from .conftest import LOCATION_ID, POWER, VEHICLE_ID, advance, make_entry, set_car
from .test_add_session import _add, _month
from .test_add_session import _setup as _add_setup
from .test_match import _reading, _session
from .test_meter import _call, _device, _state
from .test_meter import _setup as _meter_setup

H, D = timedelta(hours=1), timedelta(days=1)


async def test_month_counts_this_month_of_every_source(hass: HomeAssistant, zone, freezer) -> None:
    """Manual sessions of this month count, last month's do not; TOTAL with a monthly reset."""
    entry = make_entry()
    vehicle = await _add_setup(hass, freezer, entry)
    await _add(hass, entry, vehicle, 30, location="Office")  # this month
    await _add(hass, entry, vehicle, 24 * 21, location="Office")  # 30 October
    assert _month(hass) == pytest.approx((20, 20 * 0.16, 1))
    energy = _state(hass, "sensor", "location_month_energy")
    assert energy.attributes["state_class"] == SensorStateClass.TOTAL
    assert dt_util.parse_datetime(energy.attributes["last_reset"]) == month_start(dt_util.utcnow())


async def test_live_charge_counts_without_jump_or_double_count(
    hass: HomeAssistant, zone, freezer
) -> None:
    """The total follows the charge, never drops, and ends at the stored session."""
    entry = make_entry()
    await _add_setup(hass, freezer, entry)
    runtime = entry.runtime_data
    at_store: list[list] = []
    add = runtime.store.add_session

    def add_session(rec, **kw) -> None:  # the moment the ended session goes into the Store
        add(rec, **kw)
        at_store.append(runtime.live_at(LOCATION_ID))

    runtime.store.add_session = add_session
    seen: list[float] = []
    set_car(hass, power=7000, status="Charging", soc=50)
    await hass.async_block_till_done()
    await advance(hass, freezer, 1)  # 0.12 kWh: below the minimum session energy
    assert runtime.vehicles[VEHICLE_ID].live() is not None
    assert _month(hass) == (0, 0, 0)
    for _ in range(6):
        await advance(hass, freezer, 10)
        seen.append(_month(hass)[0])
    assert seen[-1] == pytest.approx(7, abs=0.2)  # 61 min at 7 kW, before the end
    assert _month(hass)[2] == 1
    set_car(hass, power=0, status="Complete", soc=60)
    await hass.async_block_till_done()
    for _ in range(4):
        await advance(hass, freezer, 5)
        seen.append(_month(hass)[0])
    assert at_store == [[]]  # stored and live at the same time: never
    (rec,) = runtime.store.sessions
    assert seen == sorted(seen)  # no drop
    assert seen[-1] == float(round(rec.session.energy_kwh, 2))  # no jump at the end
    assert seen[-1] == pytest.approx(seen[5], abs=0.2)
    assert _month(hass)[2] == 1


async def test_meter_month_counts_imported_sessions(hass: HomeAssistant, zone, freezer) -> None:
    """Linked readings of an imported session count in the meter energy and divergent count."""
    freezer.move_to("2026-11-20 12:00:00+00:00")  # not the first hours of a month
    entry = await _meter_setup(hass, zone)
    store = entry.runtime_data.store
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 2 * H
    sid = _session(store, b, 1, 5)  # the car 5 kWh, the meter 10 kWh: divergent
    _reading(store, "1000.0", b, ReadingKind.START, sid)
    _reading(store, "1010.0", b + H, ReadingKind.END, sid)
    store.session(sid).meter_mark = MeterMark.DIVERGENT  # as the check marks it
    entry.runtime_data.meters[LOCATION_ID].changed(None)
    await hass.async_block_till_done()
    assert float(_state(hass, "sensor", "meter_month_energy").state) == pytest.approx(10)
    assert _state(hass, "sensor", "meter_divergent").state == "1"
    assert _month(hass)[::2] == pytest.approx((5, 1))


async def test_meter_month_losses_not_negative(hass: HomeAssistant, zone, freezer) -> None:
    """Meter below the car: the state is 0, not negative; the export keeps the real value."""
    freezer.move_to("2026-11-20 12:00:00+00:00")
    entry = await _meter_setup(hass, zone)
    store = entry.runtime_data.store
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 2 * H
    sid = _session(store, b, 1, 3)
    _reading(store, "1000.0", b, ReadingKind.START, sid)
    _reading(store, "1002.9", b + H, ReadingKind.END, sid)
    entry.runtime_data.meters[LOCATION_ID].changed(None)
    await hass.async_block_till_done()
    assert _state(hass, "sensor", "meter_month_losses").state == "0.0"
    export = await _call(
        hass, "export_meter_readings", config_entry_id=entry.entry_id, location=_device(hass, entry)
    )
    assert export["summary"]["losses_pct"] == -3.3


async def test_meter_month_losses_unknown_without_complete_session(
    hass: HomeAssistant, zone, freezer
) -> None:
    """A session with only a start reading: no losses to compute, the state is unknown."""
    freezer.move_to("2026-11-20 12:00:00+00:00")
    entry = await _meter_setup(hass, zone)
    store = entry.runtime_data.store
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 2 * H
    sid = _session(store, b, 1, 3)
    _reading(store, "1000.0", b, ReadingKind.START, sid)
    entry.runtime_data.meters[LOCATION_ID].changed(None)
    await hass.async_block_till_done()
    assert _state(hass, "sensor", "meter_month_losses").state == "unknown"


async def test_meter_month_losses_rounded(hass: HomeAssistant, zone, freezer) -> None:
    """A positive loss: rounded to 1 decimal in the state, not only in the frontend."""
    freezer.move_to("2026-11-20 12:00:00+00:00")
    entry = await _meter_setup(hass, zone)
    store = entry.runtime_data.store
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 2 * H
    sid = _session(store, b, 1, 3)
    _reading(store, "1000.0", b, ReadingKind.START, sid)
    _reading(store, "1003.1", b + H, ReadingKind.END, sid)
    entry.runtime_data.meters[LOCATION_ID].changed(None)
    await hass.async_block_till_done()
    assert _state(hass, "sensor", "meter_month_losses").state == "3.3"  # not 3.333...


async def test_live_refresh_is_throttled(hass: HomeAssistant, zone, freezer) -> None:
    """Many car updates in a short time: the location entities update once per 30 s."""
    entry = make_entry()
    await _add_setup(hass, freezer, entry)
    runtime = entry.runtime_data
    set_car(hass, power=7000, status="Charging", soc=50)
    await advance(hass, freezer, 5)
    notified = []
    runtime.async_notify = lambda: notified.append(dt_util.utcnow())
    start = dt_util.utcnow()  # the last notify: the tick of this minute
    for i in range(40):  # 40 power changes, 2 s apart
        freezer.tick(timedelta(seconds=2))
        hass.states.async_set(POWER, str(7000 + i), {"unit_of_measurement": "W"})
        await hass.async_block_till_done()
    assert notified == [start + timedelta(seconds=30), start + timedelta(seconds=60)]


async def test_location_month_rounded(hass: HomeAssistant, zone, freezer) -> None:
    """Energy and cost states have 2 decimals, not the raw Decimal digits."""
    entry = make_entry()
    vehicle = await _add_setup(hass, freezer, entry)
    await _add(hass, entry, vehicle, 30, location="Office", energy_kwh=10.3333)
    await hass.async_block_till_done()
    energy = _state(hass, "sensor", "location_month_energy").state
    cost = _state(hass, "sensor", "location_month_cost").state
    assert (energy, cost) == ("10.33", "1.65")  # cost 10.3333 * 0.16 = 1.653328


async def test_location_id_attribute(hass: HomeAssistant, zone, freezer) -> None:
    """N6: every location sensor carries ``location_id``, with or without a meter."""
    entry = make_entry()
    await _add_setup(hass, freezer, entry)
    assert _state(hass, "sensor", "location_month_energy").attributes["location_id"] == LOCATION_ID
    meter_entry = await _meter_setup(hass, zone)
    energy = _state(hass, "sensor", "meter_month_energy")
    assert energy.attributes["location_id"] == LOCATION_ID
    to_complete = _state(hass, "sensor", "meter_to_complete")
    assert to_complete.attributes["location_id"] == LOCATION_ID
    assert to_complete.attributes["missing"] == {}
    assert meter_entry
