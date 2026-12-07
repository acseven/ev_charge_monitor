"""Bi- and tri-hourly tariffs (R35): flow, pricing by ERSE period, new periods date, repair."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.ev_charge_monitor.const import DOMAIN
from custom_components.ev_charge_monitor.engine.models import SessionFlag

from .conftest import TARIFF_ID, charge, make_entry, set_car
from .test_add_session import _add, _setup

ISSUE = f"new_periods_date_missing_{TARIFF_ID}"
TRI_DAILY = {
    "tariff_kind": "tri",
    "periods": {"cycle": "daily", "price_vazio": 0.1, "price_cheias": 0.15, "price_ponta": 0.3},
}
BI_DAILY = {
    "tariff_kind": "bi",
    "periods": {"cycle": "daily", "price_vazio": 0.1, "price_fora_vazio": 0.2},
}


async def _start(hass: HomeAssistant, freezer, when: str, tariff: dict | None = None):
    """Entry loaded at ``when`` (UTC), with ``tariff`` as the office tariff data."""
    freezer.move_to(when)
    set_car(hass, power=0, status="Idle", soc=50)
    entry = make_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if tariff is not None:
        hass.config_entries.async_update_subentry(
            entry, entry.subentries[TARIFF_ID], data=tariff
        )
        await hass.async_block_till_done()
    return entry


def _split(rec) -> dict[str, float]:
    return {k: round(float(v), 1) for k, v in rec.session.tariff_split.items()}


@pytest.mark.usefixtures("zone")
async def test_flow_period_tariff(hass: HomeAssistant, entry) -> None:
    """Prices must match the type; simple stores no periods; reconfigure sets the date."""
    flow = hass.config_entries.subentries
    result = await flow.async_init((entry.entry_id, "tariff"), context={"source": SOURCE_USER})
    for bad in (
        {"tariff_kind": "bi", "periods": {"cycle": "daily", "price_vazio": 0.1}},
        {"tariff_kind": "bi", "price_per_kwh": 0.2, "periods": BI_DAILY["periods"]},
        {"tariff_kind": "tri", "periods": BI_DAILY["periods"]},
    ):
        result = await flow.async_configure(result["flow_id"], {"name": "Home", **bad})
        assert result["errors"] == {"base": "period_prices"}, bad
    result = await flow.async_configure(result["flow_id"], {"name": "Home", **BI_DAILY})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    sub = next(s for s in entry.subentries.values() if s.title == "Home")
    assert dict(sub.data) == BI_DAILY

    result = await flow.async_init((entry.entry_id, "tariff"), context={"source": SOURCE_USER})
    result = await flow.async_configure(
        result["flow_id"],
        {
            "name": "Plain",
            "tariff_kind": "simple",
            "price_per_kwh": 0.2,
            "periods": {"cycle": "daily"},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    plain = next(s for s in entry.subentries.values() if s.title == "Plain")
    assert dict(plain.data) == {"tariff_kind": "simple", "price_per_kwh": 0.2}

    result = await flow.async_init(
        (entry.entry_id, "tariff"),
        context={"source": SOURCE_RECONFIGURE, "subentry_id": sub.subentry_id},
    )
    periods = BI_DAILY["periods"] | {"new_periods_from": "2027-09-15"}
    result = await flow.async_configure(
        result["flow_id"], {"name": "Home", "tariff_kind": "bi", "periods": periods}
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries[sub.subentry_id].data["periods"]["new_periods_from"] == "2027-09-15"


@pytest.mark.usefixtures("zone")
async def test_session_split_by_period(hass: HomeAssistant, freezer) -> None:
    """Tri daily, winter: 17:30-18:30 is half Cheias, half Ponta; the price is the average."""
    entry = await _start(hass, freezer, "2027-01-05 17:30:00+00:00", TRI_DAILY)  # WET = UTC
    await charge(hass, freezer)
    rec = entry.runtime_data.store.sessions[0]
    assert _split(rec) == {"cheias": 3.5, "ponta": 3.5}
    c, p = rec.session.tariff_split["cheias"], rec.session.tariff_split["ponta"]
    assert rec.price_per_kwh == (c * Decimal("0.15") + p * Decimal("0.3")) / (c + p)
    assert abs(float(rec.session.cost.total) - 1.575) < 0.02


@pytest.mark.usefixtures("zone")
@pytest.mark.parametrize(
    ("switch", "expected"),
    [(None, {"fora_vazio": 7.0}), ("2027-09-15", {"vazio": 3.5, "fora_vazio": 3.5})],
)
async def test_new_periods_from(hass: HomeAssistant, freezer, switch, expected) -> None:
    """Bi daily, 08:00-09:00 local on the switch day: old F from 08:00, new V until 08:30."""
    periods = BI_DAILY["periods"] | ({"new_periods_from": switch} if switch else {})
    tariff = {**BI_DAILY, "periods": periods}
    entry = await _start(hass, freezer, "2027-09-15 07:00:00+00:00", tariff)  # 08:00 WEST
    await charge(hass, freezer)
    assert _split(entry.runtime_data.store.sessions[0]) == expected


async def test_add_session_spread_evenly(hass: HomeAssistant, freezer) -> None:
    """A manual session has no timeline: its energy is spread evenly from start to end."""
    entry = make_entry()
    device = await _setup(hass, freezer, entry)  # 2026-11-20 12:00 UTC, winter (WET = UTC)
    hass.config_entries.async_update_subentry(entry, entry.subentries[TARIFF_ID], data=BI_DAILY)
    await hass.async_block_till_done()
    await _add(hass, entry, device, 4.5, location="Office")  # 07:30-08:30, 20 kWh
    rec = entry.runtime_data.store.sessions[-1]
    assert rec.session.tariff_split == {"vazio": Decimal(10), "fora_vazio": Decimal(10)}
    assert rec.price_per_kwh == Decimal("0.15")
    assert "price_today" in rec.session.flags

    start = dt_util.utcnow() - timedelta(hours=15)  # 21:00-00:00: 1 h Fora de vazio, 2 h Vazio
    end = start + timedelta(hours=3)
    await _add(hass, entry, device, 15, end=end, energy_kwh=7, location="Office")
    (new,) = [r for r in entry.runtime_data.store.sessions if r.session.energy_kwh == 7]
    split = new.session.tariff_split
    assert split.keys() == {"fora_vazio", "vazio"}
    assert sum(split.values()) == Decimal(7)  # exact: 7 / 3 h has no finite Decimal


@pytest.mark.usefixtures("zone")
async def test_relocate_corrected_keeps_price_and_split(hass: HomeAssistant, freezer) -> None:
    """A typed cost stays, and so do the price and the split it was stored with."""
    entry = await _start(hass, freezer, "2027-01-05 17:30:00+00:00", TRI_DAILY)
    await charge(hass, freezer)
    rec = entry.runtime_data.store.sessions[0]
    rec.session.flags.add(SessionFlag.COST_CORRECTED)
    price, split = rec.price_per_kwh, dict(rec.session.tariff_split)
    entry.runtime_data.relocate(rec, "other")
    assert rec.session.location_id == "other"
    assert (rec.price_per_kwh, rec.session.tariff_split) == (price, split)


@pytest.mark.usefixtures("zone")
async def test_repair_new_periods_date(hass: HomeAssistant, freezer) -> None:
    """From 2027-07-01 a bi/tri tariff without the date gets an issue; the date clears it."""
    registry = ir.async_get(hass)
    entry = await _start(hass, freezer, "2027-06-30 20:00:00+00:00", BI_DAILY)
    assert registry.async_get_issue(DOMAIN, ISSUE) is None  # before July 2027
    midnight = dt_util.start_of_local_day(dt_util.now() + timedelta(days=1))
    freezer.move_to(midnight + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    issue = registry.async_get_issue(DOMAIN, ISSUE)
    assert issue is not None
    assert issue.translation_key == "new_periods_date_missing"
    assert issue.translation_placeholders == {"tariff": "Office tariff"}

    data = {**BI_DAILY, "periods": BI_DAILY["periods"] | {"new_periods_from": "2027-10-01"}}
    hass.config_entries.async_update_subentry(entry, entry.subentries[TARIFF_ID], data=data)
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, ISSUE) is None

    hass.config_entries.async_update_subentry(
        entry, entry.subentries[TARIFF_ID], data={"price_per_kwh": 0.16}
    )
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, ISSUE) is None  # simple: never
