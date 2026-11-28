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

from custom_components.ev_charge_monitor.const import DOMAIN
from custom_components.ev_charge_monitor.engine.meter import MeterReading, ReadingKind
from custom_components.ev_charge_monitor.engine.models import Session, SessionFlag
from custom_components.ev_charge_monitor.store import StoredSession

from .conftest import LOCATION_ID, VEHICLE_ID, charge
from .test_meter import PHONE, _call, _device, _setup

H, M, D = timedelta(hours=1), timedelta(minutes=1), timedelta(days=1)


def _session(store, start, hours: float, kwh: float, *flags: str, live: bool = False) -> str:
    s = Session(start=start, end=start + hours * H, energy_kwh=Decimal(str(kwh)))
    s.location_id, s.flags = LOCATION_ID, set(flags) if live else {SessionFlag.IMPORTED, *flags}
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
    r7b = _reading(store, "1040.0", b + 6 * D - 10 * M)  # two claims, both on a taken start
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
        r7b: "has_reading",  # has_reading wins over same_candidate
        r8: "same_candidate",
        r9: "same_candidate",
    }
    several = next(i for i in dry["not_linked"] if i["reading_id"] == r5)["candidates"]
    assert several == [{"session_id": s3, "kind": "end"}, {"session_id": s4, "kind": "start"}]
    assert dry["counts"] == {"linked": 4, "not_linked": 6, "relocated": 0}
    checks = {i["reading_id"]: i["check"] for i in dry["linked"]}
    assert checks[r1] == checks[r2]  # r1 and r2 complete s1 in the same call
    assert checks[r2]["status"] == "ok"
    assert checks[r4]["status"] == "pct_above"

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
    assert empty["counts"] == {"linked": 0, "not_linked": 0, "relocated": 0}


async def test_match_live_session_normal_imported_quiet(hass: HomeAssistant, zone) -> None:
    """Live: push and Repairs issue, also via the match and at restore. Imported: never (7)."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE, repairs_issue=True)
    store, meter = entry.runtime_data.store, entry.runtime_data.meters[LOCATION_ID]
    issues = ir.async_get(hass)
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 20 * D  # before meter mode
    live = _session(store, b, 2, 10, live=True)
    imp = _session(store, b + D, 2, 10)
    other = _session(store, b + 2 * D, 2, 10)
    r1 = _reading(store, "1000.0", b + 5 * M)
    r2 = _reading(store, "1020.0", b + 2 * H + 5 * M)  # meter 20 kWh, car 10: divergent
    r3 = _reading(store, "1020.0", b + D + 5 * M)
    _reading(store, "1040.0", b + D + 2 * H, ReadingKind.END, imp)  # end already there
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}

    # One linked reading does not make an old live session "to complete" (review item 1).
    await _call(hass, "match_meter_readings", **base, start=b - D, end=b + H, dry_run=False)
    assert store.reading(r1).session_id == live
    assert meter.to_complete() == []
    assert meter.target(ReadingKind.END) is None
    assert {r.session_id for r in meter.rows()} == {live, imp}  # the export has them

    period = {"start": b + H, "end": b + 2 * D}
    state = [(r.meter_mark, r.session.cost) for r in store.sessions]
    tags = dict(store.notifications)
    dry = await _call(hass, "match_meter_readings", **base, **period)
    assert [(r.meter_mark, r.session.cost) for r in store.sessions] == state
    assert store.notifications == tags
    assert not calls
    assert not issues.issues
    checks = {i["reading_id"]: i["check"]["status"] for i in dry["linked"]}
    assert checks == {r2: "pct_above", r3: "pct_above"}  # a start that completes a session

    await _call(hass, "match_meter_readings", **base, **period, dry_run=False)
    await hass.async_block_till_done()
    assert store.session(live).meter_mark == store.session(imp).meter_mark == "divergent"
    assert len(calls) == 1  # the live session only
    assert set(issues.issues) == {(DOMAIN, f"meter_divergent_{live}")}

    result = await _call(
        hass, "set_session_meter", config_entry_id=entry.entry_id, session_id=other,
        start_reading=1040, end_reading=1070,
    )  # fmt: skip
    assert result["status"] == "divergent"
    assert len(calls) == 1
    assert len(issues.issues) == 1

    ir.async_delete_issue(hass, DOMAIN, f"meter_divergent_{live}")
    meter.restore()
    assert set(issues.issues) == {(DOMAIN, f"meter_divergent_{live}")}


async def test_match_edges(hass: HomeAssistant, zone) -> None:
    """Tie, a validation error in the middle of a call, and the exclusive end of the period."""
    entry = await _setup(hass, zone)
    store = entry.runtime_data.store
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 20 * D
    s_a = _session(store, b, 2, 1)
    s_v = _session(store, b + D, 2, 1)
    s_t = _session(store, b + 2 * D, 2, 1)
    s_c = _session(store, b + 3 * D, 2, 1)
    s_e = _session(store, b + 4 * D, 2, 1)
    r_a = _reading(store, "1100.0", b + 5 * M)
    _reading(store, "1200.0", b + D - H, ReadingKind.END, s_v)
    r_v = _reading(store, "1900.0", b + D + 5 * M)  # start above its end
    r_t = _reading(store, "2000.0", b + 2 * D + H)  # as near the start as the end
    r_c = _reading(store, "2100.0", b + 3 * D + 5 * M)
    r_e = _reading(store, "2200.0", b + 4 * D)  # on the end of the period: out
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}
    old_v = store.reading(r_v)

    out = await _call(hass, "match_meter_readings", **base, start=b, end=b + 4 * D, dry_run=False)
    assert {i["reading_id"]: i["session_id"] for i in out["linked"]} == {r_a: s_a, r_c: s_c}
    reasons = {i["reading_id"]: i["reason"] for i in out["not_linked"]}
    assert reasons == {r_v: "negative_session_energy", r_t: "several_candidates"}
    tie = next(i for i in out["not_linked"] if i["reading_id"] == r_t)["candidates"]
    assert tie == [{"session_id": s_t, "kind": "start"}, {"session_id": s_t, "kind": "end"}]
    assert store.reading(r_v) == old_v  # nothing partly written
    assert store.session_reading(s_v, ReadingKind.START) is None
    assert store.reading(r_e).kind is ReadingKind.STANDALONE

    out = await _call(hass, "match_meter_readings", **base, start=b + 4 * D, end=b + 5 * D)
    assert [(i["reading_id"], i["session_id"]) for i in out["linked"]] == [(r_e, s_e)]


async def test_match_start_window_both_directions(hass: HomeAssistant, zone) -> None:
    """A start photo links up to the window before or after the start; the bounds are inclusive."""
    entry = await _setup(hass, zone)
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 20 * D
    store = entry.runtime_data.store
    expect = {}
    for day, offset, links in [
        (0, -60, True),  # photo 60 min before the charge starts
        (1, 60, True),  # photo 60 min after the start
        (2, -120, True),  # start = ts + window
        (3, 120, True),  # start = ts - window
        (4, -121, False),
        (5, 121, False),
    ]:
        sid = _session(store, b + day * D, 5, 1)  # 5 h: the end is never a candidate
        rid = _reading(store, f"{1100 + 10 * day}.0", b + day * D + offset * M)
        expect[rid] = sid if links else None
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}

    out = await _call(hass, "match_meter_readings", **base, start=b - D, end=b + 6 * D)
    got = {i["reading_id"]: i["session_id"] for i in out["linked"]}
    got |= {i["reading_id"]: None for i in out["not_linked"] if i["reason"] == "no_candidate"}
    assert got == expect
    assert {i["kind"] for i in out["linked"]} == {"start"}


async def test_match_end_window_both_directions(hass: HomeAssistant, zone) -> None:
    """An end photo links up to the window before or after the end; the bounds are inclusive."""
    entry = await _setup(hass, zone)
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 20 * D
    store = entry.runtime_data.store
    expect = {}
    for day, offset, links in [
        (0, 60, True),  # photo 60 min after the charge ends
        (1, -60, True),  # photo 60 min before the end
        (2, 120, True),  # end = ts - window
        (3, -120, True),  # end = ts + window
        (4, 121, False),
        (5, -121, False),
    ]:
        sid = _session(store, b + day * D, 5, 1)  # 5 h: the start is never a candidate
        rid = _reading(store, f"{1100 + 10 * day}.0", b + day * D + 5 * H + offset * M)
        expect[rid] = sid if links else None
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}

    out = await _call(hass, "match_meter_readings", **base, start=b - D, end=b + 7 * D)
    got = {i["reading_id"]: i["session_id"] for i in out["linked"]}
    got |= {i["reading_id"]: None for i in out["not_linked"] if i["reason"] == "no_candidate"}
    assert got == expect
    assert {i["kind"] for i in out["linked"]} == {"end"}


async def test_match_short_session_nearer_end(hass: HomeAssistant, zone) -> None:
    """A 1 h session is in both windows for every near reading: the nearer end counts."""
    entry = await _setup(hass, zone)
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 20 * D
    store = entry.runtime_data.store
    cases = [(-50, "start"), (20, "start"), (40, "end"), (110, "end"), (30, None)]
    expect = {}
    for day, (offset, kind) in enumerate(cases):
        sid = _session(store, b + day * D, 1, 1)
        rid = _reading(store, f"{1100 + 10 * day}.0", b + day * D + offset * M)
        expect[rid] = kind and (sid, kind)
    base = {"config_entry_id": entry.entry_id, "location": _device(hass, entry)}

    out = await _call(hass, "match_meter_readings", **base, start=b - D, end=b + 6 * D)
    got = {i["reading_id"]: (i["session_id"], i["kind"]) for i in out["linked"]}
    tie = [i for i in out["not_linked"] if i["reason"] == "several_candidates"]
    got |= {i["reading_id"]: None for i in tie}  # the midpoint: as near the start as the end
    assert got == expect
    assert [c["kind"] for c in tie[0]["candidates"]] == ["start", "end"]
