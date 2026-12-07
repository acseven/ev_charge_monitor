"""Savings vs diesel (R5): km x L/100 km / 100 x fuel price - the EV cost, per hour."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_import_statistics
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from custom_components.ev_charge_monitor import savings
from custom_components.ev_charge_monitor.const import DOMAIN

from .conftest import VEHICLE_ID, make_entry, step1
from .test_add_session import _add
from .test_backfill import _rows
from .test_import import NOW

ODOMETER, PRICE = "sensor.x", "sensor.price"
STAT = f"ev_charge_monitor:vehicle_{VEHICLE_ID}_savings"
H = timedelta(hours=1)


async def _setup(hass: HomeAssistant, freezer, **settings):
    """Odometer 1000 km at 08:30, 1100 km at 09:30; a 20 kWh session at 07:00 (3.20)."""
    for ts, km in ((NOW - 3.5 * H, 1000), (NOW - 2.5 * H, 1100)):
        freezer.move_to(ts)
        hass.states.async_set(ODOMETER, str(km), {"unit_of_measurement": "km"})
    freezer.move_to(NOW)
    entry = make_entry()
    entry.add_to_hass(hass)
    sub = entry.subentries[VEHICLE_ID]
    data = {**sub.data, "savings": {"diesel_l_100km": 5.5, **settings}}
    hass.config_entries.async_update_subentry(entry, sub, data=data)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, VEHICLE_ID), entry.entry_id)
    await _add(hass, entry, device.id, 5, location="Office")  # 20 kWh x 0.16
    return await _rows(hass, STAT)


@pytest.mark.parametrize(
    ("settings", "fuel"),
    [
        ({"fuel_price": 1.6, "odometer_entity": ODOMETER}, 100 * 0.055 * 1.6),
        ({"fuel_price": 1.6, "fuel_price_entity": PRICE, "odometer_entity": ODOMETER}, 11.0),
    ],
    ids=["fixed_price", "sensor_price"],
)
async def test_savings_rows(hass: HomeAssistant, zone, freezer, settings, fuel) -> None:
    """The EV cost in the charge hour, the diesel cost in the driving hour; the sensor wins."""
    freezer.move_to(NOW - 4 * H)
    hass.states.async_set(PRICE, "2.0")  # read only when it is the price entity
    rows = await _setup(hass, freezer, **settings)
    assert [r[0] for r in rows] == [NOW - i * H for i in range(5, 0, -1)]  # 07:00 to 11:00
    assert [r[1] for r in rows] == pytest.approx([-3.2, 0, fuel, 0, 0])
    assert rows[-1][2] == pytest.approx(fuel - 3.2)


@pytest.mark.parametrize(
    "settings",
    [
        {"fuel_price": 1.6},
        {"odometer_entity": ODOMETER},
        {"diesel_l_100km": 0, "fuel_price": 1.6, "odometer_entity": ODOMETER},
    ],
    ids=["no_odometer", "no_price", "no_consumption"],
)
async def test_no_statistic_without_settings(hass: HomeAssistant, zone, freezer, settings) -> None:
    assert await _setup(hass, freezer, **settings) == []


FIXED = {"fuel_price": 1.6, "odometer_entity": ODOMETER}


async def test_oldest_session_deleted(hass: HomeAssistant, zone, freezer) -> None:
    """The series then starts later: no old rows (with old sums) stay before the new start."""
    await _setup(hass, freezer, **FIXED)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, VEHICLE_ID), entry.entry_id)
    await _add(hass, entry, device.id, 2, location="Office")  # 10:00, 3.20
    (oldest, _) = sorted(entry.runtime_data.store.sessions, key=lambda r: r.session.start)
    await hass.services.async_call(
        DOMAIN,
        "delete_session",
        {
            "config_entry_id": entry.entry_id,
            "session_id": oldest.session.session_id,
            "dry_run": False,
        },
        blocking=True,
        return_response=True,
    )
    rows = await _rows(hass, STAT)
    assert [r[0] for r in rows] == [NOW - 2 * H, NOW - H]
    assert [r[2] for r in rows] == pytest.approx([-3.2, -3.2])


async def test_writes_do_not_overlap(hass: HomeAssistant, zone, freezer, monkeypatch) -> None:
    """Two writes at once: a stale one would finish last and bring back deleted rows."""
    await _setup(hass, freezer, **FIXED)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    real, running, peak = savings._values, 0, 0

    async def spy(*args, **kwargs):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        try:
            await asyncio.sleep(0)  # a real read waits for the recorder: let the other write in
            return await real(*args, **kwargs)
        finally:
            running -= 1

    monkeypatch.setattr(savings, "_values", spy)
    await asyncio.gather(*(savings.async_write(entry.runtime_data) for _ in range(2)))
    assert peak == 1


async def test_kept_values_when_history_is_gone(hass: HomeAssistant, zone, freezer, monkeypatch):
    """History purged, no statistics: the km and prices used before are kept, not 0 km."""
    before = await _setup(hass, freezer, **FIXED)
    monkeypatch.setattr(savings, "_read", lambda *a, **k: iter([]))
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    await savings.async_write(entry.runtime_data)
    assert await _rows(hass, STAT) == before


async def test_form_section_default_and_saved(hass: HomeAssistant, entry) -> None:
    """A vehicle saved before the section: 5.5 L/100 km is suggested; the section is saved."""
    result = await entry.start_subentry_reconfigure_flow(hass, VEHICLE_ID)
    (inner,) = [v for k, v in result["data_schema"].schema.items() if str(k) == "savings"]
    suggested = {str(k): (k.description or {}).get("suggested_value") for k in inner.schema.schema}
    assert suggested["diesel_l_100km"] == 5.5
    sub = entry.subentries[VEHICLE_ID]
    section = {"diesel_l_100km": 6.0, "fuel_price": 1.6, "odometer_entity": ODOMETER}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"name": sub.title, **step1(sub.data), "savings": section},
    )
    flow = hass.config_entries.subentries
    result = await flow.async_configure(result["flow_id"], {"charging_values": ["Charging"]})
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries[VEHICLE_ID].data["savings"] == section


def test_price_fallback_and_odometer_reset() -> None:
    """Entity unavailable: the fixed price; no fixed price: its last value; a lower km: 0 km."""
    hours = [NOW + i * H for i in range(4)]
    odometer = {hours[0]: Decimal(100), hours[1]: Decimal(200), hours[2]: Decimal(50)}
    odometer[hours[3]] = Decimal(150)
    prices = {hours[1]: Decimal(2)}
    fixed = savings.Settings(Decimal(10), Decimal(1), PRICE, ODOMETER)
    out = savings.hourly_savings(hours, odometer, prices, fixed, {hours[3]: Decimal(4)})
    assert list(out.values()) == [0, 20, 0, 10 - 4]  # 100 km x 0.1 L x 2; reset; then 1
    no_fixed = savings.Settings(Decimal(10), None, PRICE, ODOMETER)
    out = savings.hourly_savings(hours, odometer, prices, no_fixed, {})
    assert out[hours[3]] == 20  # the last entity price, 2


def test_odometer_jump_counts_as_reset() -> None:
    """0 at a restart, then the real value: no 1000 km hour; 300 km in one hour still count."""
    hours = [NOW + i * H for i in range(4)]
    km = [Decimal(v) for v in (1000, 0, 1000, 1300)]
    fixed = savings.Settings(Decimal(10), Decimal(1), None, ODOMETER)
    out = savings.hourly_savings(hours, dict(zip(hours, km, strict=True)), {}, fixed, {})
    assert list(out.values()) == [0, 0, 0, 30]


def _odometer_statistics(hass: HomeAssistant, rows: dict[timedelta, float]) -> None:
    """Long-term statistics of a total_increasing odometer, as the recorder keeps them."""
    meta = StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=None,
        source="recorder",
        statistic_id=ODOMETER,
        unit_class="distance",
        unit_of_measurement="km",
    )
    async_import_statistics(
        hass, meta, [StatisticData(start=NOW - ago, state=km, sum=km) for ago, km in rows.items()]
    )


async def test_odometer_gap_from_car_statistics(hass: HomeAssistant, zone, freezer) -> None:
    """R29: hours before the first state in the history take the odometer's long-term statistics."""
    _odometer_statistics(hass, {6 * H: 900, 5 * H: 950})
    rows = await _setup(hass, freezer, **FIXED)  # first session 07:00; first state 08:30 (1000)
    assert rows[1][1] == pytest.approx(50 * 0.055 * 1.6)  # 950 -> 1000: the gap counts at 08:00
    assert rows[2][1] == pytest.approx(100 * 0.055 * 1.6)


async def test_no_odometer_history_starts_at_first_reading(
    hass: HomeAssistant, zone, freezer
) -> None:
    """No long-term statistics for the odometer: savings start at its first reading."""
    rows = await _setup(hass, freezer, **FIXED)
    assert rows[1][1] == 0  # no earlier value: no km for the first reading
    assert rows[2][1] == pytest.approx(100 * 0.055 * 1.6)
