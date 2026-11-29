"""Allowed meter below car (%): the marks follow the option after a change, quietly."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_mock_service

from custom_components.ev_charge_monitor.const import DOMAIN
from custom_components.ev_charge_monitor.engine.meter import MeterMark, ReadingKind, Thresholds
from custom_components.ev_charge_monitor.meter import ISSUE_PREFIX

from .conftest import LOCATION_ID
from .test_match import _reading, _session
from .test_meter import PHONE, _setup

H, D = timedelta(hours=1), timedelta(days=1)


def _metered(store, b, car: float, meter: str, mark: MeterMark, **kw) -> str:
    sid = _session(store, b, 1, car, **kw)
    _reading(store, "1000.0", b, ReadingKind.START, sid)
    _reading(store, f"{1000 + float(meter):.1f}", b + H, ReadingKind.END, sid)
    store.session(sid).meter_mark = mark
    return sid


async def _set_below(hass: HomeAssistant, entry, pct: float):
    """Reconfigure the location (the entry reloads); the new runtime's store."""
    await entry.runtime_data.store.async_save()
    sub = entry.subentries[LOCATION_ID]
    meter = dict(sub.data["meter"]) | {"check_below_pct": pct}
    hass.config_entries.async_update_subentry(entry, sub, data={**sub.data, "meter": meter})
    await hass.async_block_till_done()
    return entry.runtime_data.store


def _marks(store, *sids: str) -> list[MeterMark]:
    return [store.session(s).meter_mark for s in sids]


async def test_marks_follow_the_option_quietly(hass: HomeAssistant, zone) -> None:
    """4 % below: divergent at 0 %, verified at 5 %; imported never gets an issue or a push."""
    calls = async_mock_service(hass, "notify", PHONE)
    entry = await _setup(hass, zone, notify_target=PHONE, repairs_issue=True)
    store = entry.runtime_data.store
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 5 * D
    live = _metered(store, b, 10, "9.6", MeterMark.DIVERGENT, live=True)
    accepted = _metered(store, b + D, 10, "9.6", MeterMark.ACCEPTED, live=True)
    imported = _metered(store, b + 2 * D, 10, "9.6", MeterMark.VERIFIED)
    no_car = _metered(store, b + 3 * D, 0, "1.0", MeterMark.NONE, live=True)
    still = _metered(store, b + 4 * D, 10, "9.2", MeterMark.ACCEPTED, live=True)  # 8 % below
    store.notifications["evcm_check"] = {
        "session_id": live,
        "kind": "check",
        "location_id": LOCATION_ID,
    }
    issues = ir.async_get(hass)
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_PREFIX + live,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="meter_divergent",
    )

    store = await _set_below(hass, entry, 5)
    assert _marks(store, live, imported, no_car) == [MeterMark.VERIFIED] * 2 + [MeterMark.NONE]
    assert _marks(store, accepted, still) == [MeterMark.ACCEPTED] * 2  # OK or not: it stays
    assert not issues.async_get_issue(DOMAIN, ISSUE_PREFIX + live)
    assert "evcm_check" not in store.notifications

    store = await _set_below(hass, entry, 0)
    assert _marks(store, live, imported, no_car) == [MeterMark.DIVERGENT] * 2 + [MeterMark.NONE]
    assert _marks(store, accepted, still) == [MeterMark.ACCEPTED] * 2
    assert not issues.async_get_issue(DOMAIN, ISSUE_PREFIX + imported)  # quiet, also in restore
    assert issues.async_get_issue(DOMAIN, ISSUE_PREFIX + live)  # live: as at every restart
    assert [c.data["message"] for c in calls] == ["clear_notification"]  # no check push


async def test_recheck_saves_only_on_a_change(hass: HomeAssistant, zone, monkeypatch) -> None:
    entry = await _setup(hass, zone)
    store, meter = entry.runtime_data.store, entry.runtime_data.meters[LOCATION_ID]
    b = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - 2 * D
    sid = _metered(store, b, 10, "9.6", MeterMark.DIVERGENT, live=True)
    saves = []
    monkeypatch.setattr(store, "schedule_save", lambda: saves.append(1))
    meter.recheck()
    assert (saves, _marks(store, sid)) == ([], [MeterMark.DIVERGENT])  # nothing changed
    sid2 = _metered(store, b + D, 10, "10.0", MeterMark.DIVERGENT, live=True)
    meter.recheck()
    assert (saves, _marks(store, sid2)) == ([1], [MeterMark.VERIFIED])


async def test_default_three_pct_explicit_zero_kept(hass: HomeAssistant, zone) -> None:
    """No stored value: the default, 3 %; a stored 0 stays 0 (no migration)."""
    entry = await _setup(hass, zone)
    assert "check_below_pct" not in entry.subentries[LOCATION_ID].data["meter"]
    assert entry.runtime_data.meters[LOCATION_ID].thresholds.below_pct == 3
    assert Thresholds().below_pct == 3  # the engine default is the same
    await _set_below(hass, entry, 0)
    assert entry.runtime_data.meters[LOCATION_ID].thresholds.below_pct == 0
