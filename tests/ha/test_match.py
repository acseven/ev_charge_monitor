"""Auto-match of meter readings (plan 02, section 8.2) and ``source`` in export rows."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_mock_service

from custom_components.ev_charge_monitor.engine.meter import MeterReading, ReadingKind
from custom_components.ev_charge_monitor.engine.models import Session, SessionFlag
from custom_components.ev_charge_monitor.store import StoredSession

from .conftest import LOCATION_ID, VEHICLE_ID, charge
from .test_meter import PHONE, _call, _device, _setup

H, M, D = timedelta(hours=1), timedelta(minutes=1), timedelta(days=1)


def _session(store, start, hours: float, kwh: float, *flags: str) -> str:
    s = Session(start=start, end=start + hours * H, energy_kwh=Decimal(str(kwh)))
    s.location_id, s.flags = LOCATION_ID, {SessionFlag.IMPORTED, *flags}
    store.add_session(StoredSession(VEHICLE_ID, s), save=False)
    return s.session_id


def _reading(store, value: str, ts, kind=ReadingKind.STANDALONE, session_id=None) -> str:
    r = MeterReading(LOCATION_ID, kind, Decimal(value), ts, session_id)
    store.meter_readings.append(r)
    return r.reading_id


async def test_match_links_one_candidate_quietly(hass: HomeAssistant, zone, freezer) -> None:
    """One candidate links; the others are listed with a reason; no push, no Repairs issue."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE, repairs_issue=True)
    store, meter = entry.runtime_data.store, entry.runtime_data.meters[LOCATION_ID]
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 20 * D  # before meter mode
    s1 = _session(store, b, 2, 10)  # 2 h: shorter than the window, the nearer end wins
    s2 = _session(store, b + D, 3, 10, SessionFlag.MANUAL)
    s3 = _session(store, b + 2 * D, 1, 5)
    s4 = _session(store, b + 2 * D + 90 * M, 2.5, 5)
    s5 = _session(store, b + 6 * D, 2, 5)
    _session(store, b + 7 * D, 5, 8)  # r8 and r9 both claim its start
    r1 = _reading(store, "1000.0", b + 5 * M)
    r2 = _reading(store, "1010.0", b + 2 * H + 10 * M)
    r3 = _reading(store, "1010.0", b + D - 5 * M)
    r4 = _reading(store, "1030.0", b + D + 3 * H + 5 * M)  # meter 20 kWh, car 10: divergent
    r5 = _reading(store, "1031.0", b + 2 * D + 75 * M)  # end of s3 and start of s4
    r6 = _reading(store, "1040.0", b + 5 * D)
    _reading(store, "1040.0", b + 6 * D, ReadingKind.START, s5)
    r7 = _reading(store, "1040.5", b + 6 * D + 10 * M)
    r8 = _reading(store, "1041.0", b + 7 * D - 10 * M)
    r9 = _reading(store, "1041.5", b + 7 * D + 5 * M)
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}
    period = {"start": b - D, "end": b + 8 * D}
    before = [r.to_dict() for r in store.meter_readings]

    dry = await _call(hass, "match_meter_readings", **base, **period)
    assert [r.to_dict() for r in store.meter_readings] == before  # a dry run stores nothing
    links = {i["reading_id"]: (i["session_id"], i["kind"]) for i in dry["linked"]}
    assert links == {r1: (s1, "start"), r2: (s1, "end"), r3: (s2, "start"), r4: (s2, "end")}
    assert next(i for i in dry["linked"] if i["reading_id"] == r4)["warnings"] == [
        "inconsistent_with_car"
    ]
    reasons = {i["reading_id"]: i["reason"] for i in dry["not_linked"]}
    assert reasons == {
        r5: "several_candidates",
        r6: "no_candidate",
        r7: "has_reading",
        r8: "same_candidate",
        r9: "same_candidate",
    }
    several = next(i for i in dry["not_linked"] if i["reading_id"] == r5)["candidates"]
    assert several == [{"session_id": s3, "kind": "end"}, {"session_id": s4, "kind": "start"}]
    assert dry["counts"] == {"linked": 4, "not_linked": 5}

    real = await _call(hass, "match_meter_readings", **base, **period, dry_run=False)
    await hass.async_block_till_done()
    assert real["linked"] == dry["linked"]
    assert store.reading(r1).kind is ReadingKind.START
    assert store.reading(r1).ts == b + 5 * M  # the photo time stays
    assert store.session(s1).meter_mark == "verified"
    assert store.session(s2).meter_mark == "divergent"
    assert not calls  # no push
    assert not ir.async_get(hass).issues  # no Repairs issue

    # Old sessions with a linked reading are in the export; s3, s4 and s6 are not (Q-S6).
    await charge(hass, freezer)
    sources = {r.session_id: r.source for r in meter.rows()}
    live = store.sessions[-1].session.session_id
    assert sources == {s1: "imported", s2: "manual", s5: "imported", live: "live"}

    again = await _call(hass, "match_meter_readings", **base, **period, dry_run=False)
    assert again["counts"]["linked"] == 0  # linked readings are not standalone any more


async def test_match_period_errors(hass: HomeAssistant, zone) -> None:
    entry = await _setup(hass, zone)
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}
    now = dt_util.utcnow()
    with pytest.raises(ServiceValidationError):
        await _call(hass, "match_meter_readings", **base, start=now, end=now - H)
    empty = await _call(hass, "match_meter_readings", **base, start=now - D, end=now)
    assert empty["counts"] == {"linked": 0, "not_linked": 0}
