"""Km limit of a leasing or renting contract (R4): form, sensors, anchors, alerts, privacy."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_import_statistics
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import async_mock_service
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from custom_components.ev_charge_monitor import contract as km_contract
from custom_components.ev_charge_monitor import savings
from custom_components.ev_charge_monitor.const import DOMAIN
from custom_components.ev_charge_monitor.diagnostics import (
    REDACTED,
    async_get_config_entry_diagnostics,
)

from .conftest import VEHICLE_DATA, VEHICLE_ID, make_entry, set_car, step1

ODOMETER = "sensor.x"  # the odometer, as in test_savings
PHONE = "mobile_app_phone"
NOW = datetime(2026, 4, 14, tzinfo=UTC)  # 400 days after the start of TOTAL
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)

TOTAL = {
    "contract_start": "2025-03-10",
    "contract_end": "2028-03-10",
    "km_limit_kind": "total",
    "km_limit": 45000,
    "contract_start_km": 1200,
    "excess_price": 0.10,
    "alert_step_pct": 10,
}
KEYS = (
    "contract_km_used",
    "contract_km_left",
    "contract_km_forecast_90d",
    "contract_km_forecast_avg",
    "contract_excess_km",
    "contract_excess_cost",
    "contract_max_km_day",
)


def _statistics(hass: HomeAssistant, rows: dict[datetime, float]) -> None:
    """Hourly long-term statistics of the odometer (row start -> km)."""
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
        hass, meta, [StatisticData(start=t, state=km, sum=km) for t, km in rows.items()]
    )


async def _setup(
    hass: HomeAssistant,
    freezer,
    contract: dict | None = TOTAL,
    *,
    km: float = 17200,
    stats: dict[datetime, float] | None = None,
    odometer: bool = True,
    phone: bool = True,
):
    """Car at 17 200 km (16 000 used); 90 days ago 12 700 km (50 km/day)."""
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to(NOW)
    calls = async_mock_service(hass, "notify", PHONE) if phone else []
    set_car(hass, power=0, status="Idle", soc=50)
    hass.states.async_set(ODOMETER, str(km), {"unit_of_measurement": "km"})
    _statistics(hass, {NOW - 90 * DAY: 12700} if stats is None else stats)
    await async_wait_recording_done(hass)
    data = VEHICLE_DATA | {"alerts": {"notify_target": PHONE}}
    if odometer:
        data |= {"savings": {"odometer_entity": ODOMETER}}
    if contract is not None:
        data |= {"contract": contract}
    entry = make_entry(data)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _refresh(hass, entry)
    return entry, calls


async def _refresh(hass: HomeAssistant, entry) -> None:
    """The hourly refresh (anchors and alerts), then the sensors."""
    await km_contract.async_refresh(entry.runtime_data)
    await hass.async_block_till_done()


def _state(hass: HomeAssistant, key: str):
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{VEHICLE_ID}_{key}")
    return None if entity_id is None else hass.states.get(entity_id)


def _value(hass: HomeAssistant, key: str) -> float:
    return float(_state(hass, key).state)


async def test_total_contract_sensors(hass: HomeAssistant, zone, freezer) -> None:
    """400 days, 16 000 km of 45 000; 50 km/day lately, 40 on average; 696 days left."""
    await _setup(hass, freezer)
    assert _value(hass, "contract_km_used") == 16000
    assert _value(hass, "contract_km_left") == 29000
    assert _value(hass, "contract_km_forecast_90d") == 50800
    assert _value(hass, "contract_km_forecast_avg") == 43840
    assert _value(hass, "contract_excess_km") == 5800
    assert _value(hass, "contract_excess_cost") == pytest.approx(580)
    assert _value(hass, "contract_max_km_day") == pytest.approx(29000 / 696)
    used = _state(hass, "contract_km_used")
    assert used.attributes["unit_of_measurement"] == "km"
    assert used.attributes["device_class"] == "distance"
    assert used.attributes["period_start"] == "2025-03-10"
    assert used.attributes["period_end"] == "2028-03-10"
    assert used.attributes["limit"] == 45000.0
    assert _state(hass, "contract_excess_cost").attributes["unit_of_measurement"] == "EUR"
    assert _state(hass, "contract_max_km_day").attributes["unit_of_measurement"] == "km/d"


@pytest.mark.parametrize(
    ("contract", "odometer"), [(None, True), (TOTAL, False)], ids=["no_contract", "no_odometer"]
)
async def test_no_sensors_without_contract_or_odometer(
    hass: HomeAssistant, zone, freezer, contract, odometer
) -> None:
    await _setup(hass, freezer, contract, odometer=odometer)
    assert all(_state(hass, key) is None for key in KEYS)


ANNUAL = TOTAL | {
    "contract_start": "2024-04-01",
    "km_limit_kind": "annual",
    "km_limit": 15000,
    "contract_start_km": 1000,
}
YEAR2 = datetime(2026, 4, 1, tzinfo=UTC)


async def test_year_start_km_from_statistics_then_kept(
    hass: HomeAssistant, zone, freezer, monkeypatch
) -> None:
    """Contract year 3 starts on 1 April 2026 at 30 000 km; kept when the history is gone."""
    stats = {YEAR2 - HOUR: 30000, NOW - 90 * DAY: 25000}  # the row that ends at midnight
    entry, _ = await _setup(hass, freezer, ANNUAL, km=30500, stats=stats)
    assert _value(hass, "contract_km_used") == 500
    used = _state(hass, "contract_km_used")
    assert used.attributes["period_start"] == "2026-04-01"
    assert used.attributes["year_start_estimated"] is False

    async def gone(*args, **kwargs):
        return {}

    monkeypatch.setattr(savings, "_values", gone)
    await _refresh(hass, entry)
    assert _value(hass, "contract_km_used") == 500


async def test_year_start_km_estimated(hass: HomeAssistant, zone, freezer) -> None:
    """No value at the anniversary: the first value after it, marked as estimated."""
    stats = {YEAR2 + 2 * DAY: 30100}
    await _setup(hass, freezer, ANNUAL, km=30500, stats=stats)
    assert _value(hass, "contract_km_used") == 400
    assert _state(hass, "contract_km_used").attributes["year_start_estimated"] is True


async def test_alert_once_per_level(hass: HomeAssistant, zone, freezer) -> None:
    """5 800 km over (level 2): one alert with km and cost; again only at a higher level."""
    entry, calls = await _setup(hass, freezer)
    assert len(calls) == 1
    message = calls[0].data["message"]
    assert "5800 km" in message
    assert "580.00 EUR" in message
    assert calls[0].data["data"]["tag"] == f"evcm_{VEHICLE_ID[:12]}_km"
    await _refresh(hass, entry)
    assert len(calls) == 1  # same level
    hass.states.async_set(ODOMETER, "17700", {"unit_of_measurement": "km"})  # 10 166 km over
    await _refresh(hass, entry)
    assert len(calls) == 2
    hass.states.async_set(ODOMETER, "17750", {"unit_of_measurement": "km"})
    await _refresh(hass, entry)
    assert len(calls) == 2


async def test_alert_level_resets_in_a_new_contract_year(
    hass: HomeAssistant, zone, freezer
) -> None:
    entry, calls = await _setup(hass, freezer, ANNUAL, km=33000, stats={YEAR2 - HOUR: 30000})
    assert len(calls) == 1
    store = entry.runtime_data.store
    store.contracts[VEHICLE_ID]["level_period"] = "2025-04-01"  # sent in the last year
    store.contracts[VEHICLE_ID]["level"] = 9
    await _refresh(hass, entry)
    assert len(calls) == 2


async def test_no_alert_under_the_limit(hass: HomeAssistant, zone, freezer) -> None:
    _, calls = await _setup(hass, freezer, stats={NOW - 90 * DAY: 15000})  # 24 km/day
    assert calls == []


async def test_no_target_no_alert_and_no_money_in_logs(
    hass: HomeAssistant, zone, freezer, caplog
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.ev_charge_monitor")
    _, calls = await _setup(hass, freezer, phone=False)
    assert calls == []
    ours = " ".join(
        r.getMessage() for r in caplog.records if r.name.startswith("custom_components")
    )
    for secret in ("5800", "580", "45000", "17200"):
        assert secret not in ours


async def test_diagnostics_redact_the_contract(hass: HomeAssistant, zone, freezer) -> None:
    entry, _ = await _setup(hass, freezer)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    (vehicle,) = [s for s in diag["subentries"] if s["type"] == "vehicle"]
    assert vehicle["data"]["contract"] == REDACTED
    assert "45000" not in str(diag)


async def _reconfigure(hass: HomeAssistant, entry, contract: dict, odometer: bool = True):
    result = await entry.start_subentry_reconfigure_flow(hass, VEHICLE_ID)
    sub = entry.subentries[VEHICLE_ID]
    data = {"name": sub.title, **step1(sub.data), "contract": contract}
    if odometer:
        data["savings"] = {"odometer_entity": ODOMETER}
    return await hass.config_entries.subentries.async_configure(result["flow_id"], data)


async def test_form_saves_the_contract(hass: HomeAssistant, entry) -> None:
    result = await _reconfigure(hass, entry, TOTAL)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"charging_values": ["Charging"]}
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries[VEHICLE_ID].data["contract"] == TOTAL


async def test_form_default_section(hass: HomeAssistant, entry) -> None:
    """A vehicle saved before the section: annual kind and 10 % are suggested."""
    result = await entry.start_subentry_reconfigure_flow(hass, VEHICLE_ID)
    (inner,) = [v for k, v in result["data_schema"].schema.items() if str(k) == "contract"]
    suggested = {str(k): (k.description or {}).get("suggested_value") for k in inner.schema.schema}
    assert suggested["km_limit_kind"] == "annual"
    assert suggested["alert_step_pct"] == 10


@pytest.mark.parametrize(
    ("contract", "odometer", "error"),
    [
        (TOTAL | {"contract_end": "2025-03-10"}, True, "contract_dates"),
        (TOTAL, False, "contract_needs_odometer"),
        ({"contract_start": "2025-03-10", "km_limit": 45000}, True, "contract_incomplete"),
    ],
    ids=["dates", "odometer", "incomplete"],
)
async def test_form_errors(hass: HomeAssistant, entry, contract, odometer, error) -> None:
    result = await _reconfigure(hass, entry, contract, odometer)
    assert result["errors"] == {"base": error}


async def test_form_empty_section_is_no_contract(hass: HomeAssistant, entry) -> None:
    """Only the suggested kind and step: no contract, no error."""
    result = await _reconfigure(hass, entry, {"km_limit_kind": "annual", "alert_step_pct": 10})
    assert result.get("errors") in (None, {})


async def test_alert_waits_for_the_phone(hass: HomeAssistant, zone, freezer) -> None:
    """No notify service at the first check: the level is not marked as sent (review #36, 2)."""
    entry, _ = await _setup(hass, freezer, phone=False)
    calls = async_mock_service(hass, "notify", PHONE)
    await _refresh(hass, entry)
    assert len(calls) == 1


async def test_after_the_end_unknown_until_the_end_km(
    hass: HomeAssistant, zone, freezer, monkeypatch
) -> None:
    """After the end, the live odometer is not used (review #36, 4)."""
    entry, _ = await _setup(hass, freezer)

    async def no_history(*args, **kwargs):
        return {}

    monkeypatch.setattr(savings, "_values", no_history)
    freezer.move_to(datetime(2028, 3, 20, tzinfo=UTC))
    hass.states.async_set(ODOMETER, "60000", {"unit_of_measurement": "km"})
    await _refresh(hass, entry)
    assert _state(hass, "contract_km_used").state == "unknown"
