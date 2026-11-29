"""import_sessions (plan 02, slices 3-4): recorder history -> sessions; dry run and real import."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from custom_components.ev_charge_monitor.backfill import KWH, session_hours
from custom_components.ev_charge_monitor.const import DOMAIN
from custom_components.ev_charge_monitor.engine.models import EnergySegment, Session, SessionFlag
from custom_components.ev_charge_monitor.importer import tracker_fixes
from custom_components.ev_charge_monitor.store import StoredSession

from .conftest import AWAY, LOCATION_ID, OFFICE, POWER, SOC, STATUS, TRACKER, VEHICLE_ID, make_entry
from .test_add_session import _month, _snapshot, _totals
from .test_meter import meter_entry

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=dt_util.UTC)
DAY1 = datetime(2026, 11, 10, 8, 0, tzinfo=dt_util.UTC)
PERIOD = {
    "power_entity": POWER,
    "status_entity": STATUS,
    "soc_entity": SOC,
    "tracker_entity": TRACKER,
}


def _at(hass: HomeAssistant, freezer, ts: datetime, power=None, status=None, where=None, **kw):
    """Write car states at ``ts`` (the recorder keeps the frozen time)."""
    freezer.move_to(ts)
    if power is not None:
        unit = kw.get("unit", "W")
        hass.states.async_set(POWER, str(power), {"unit_of_measurement": unit})
    if status is not None:
        hass.states.async_set(STATUS, status)
    if "soc" in kw:
        hass.states.async_set(SOC, str(kw["soc"]), {"unit_of_measurement": "%"})
    if where is not None:
        hass.states.async_set(TRACKER, "not_home", {**where, "gps_accuracy": 5})


def _history(hass: HomeAssistant, freezer) -> None:
    """Office 7 kW for 1 h; one VA row; away 7 kW for 30 min."""
    _at(hass, freezer, DAY1, power=0, status="Idle", where=OFFICE, soc=40)
    _at(hass, freezer, DAY1 + timedelta(minutes=10), power=7000, status="Charging")
    _at(hass, freezer, DAY1 + timedelta(minutes=70), power=0, status="Complete", soc=50)
    _at(hass, freezer, DAY1 + timedelta(hours=5), power=5, unit="VA")
    _at(hass, freezer, DAY1 + timedelta(hours=6), power=0, unit="W")
    day2 = DAY1 + timedelta(days=2)
    _at(hass, freezer, day2, where=AWAY)
    _at(hass, freezer, day2 + timedelta(minutes=5), power=7000, status="Charging")
    _at(hass, freezer, day2 + timedelta(minutes=35), power=0, status="Complete")


async def _setup(hass: HomeAssistant, freezer, entry=None):
    freezer.move_to(NOW)
    entry = entry or make_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, VEHICLE_ID), entry.entry_id)
    assert device
    return entry, device.id


async def _dry_run(hass, entry, vehicle, start=date(2026, 11, 10), end=date(2026, 11, 19), **kw):
    data = {
        "config_entry_id": entry.entry_id,
        "vehicle": vehicle,
        "start": start,
        "end": end,
        "periods": [PERIOD],
    } | kw
    return await hass.services.async_call(
        DOMAIN, "import_sessions", data, blocking=True, return_response=True
    )


async def test_dry_run_sessions_and_nothing_stored(
    recorder_mock, hass: HomeAssistant, zone, freezer
) -> None:
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    store = entry.runtime_data.store
    stored_before = list(store.sessions)
    before = _snapshot(hass)
    calls = []
    hass.services.async_register("notify", "mobile_app_phone", calls.append)

    result = await _dry_run(hass, entry, vehicle)

    sessions = result["sessions"]
    assert [s["location_id"] for s in sessions] == [LOCATION_ID, "other"]
    assert sessions[0]["energy_kwh"] == pytest.approx(7, abs=0.05)
    assert sessions[1]["energy_kwh"] == pytest.approx(3.5, abs=0.05)
    assert all("imported" in s["flags"] and s["duplicate_of"] is None for s in sessions)
    assert all(s["source"] == "imported" for s in sessions)
    assert all("price_today" in s["flags"] for s in sessions)  # dry run shows the cost too
    assert sessions[1]["cost"] == pytest.approx(3.5 * 0.45, abs=0.02)
    totals = result["totals"]
    assert totals["sessions"] == 2
    assert totals["new"] == 2
    assert totals["duplicates"] == 0
    assert totals["energy_kwh"] == pytest.approx(10.5, abs=0.1)
    assert totals["skipped_rows"] == 1
    assert totals["with_gaps"] == 0
    period = result["periods"][0]
    assert period["skipped_rows"] == {"VA": 1}
    assert period["vocabulary"]["status"] == {"Idle": 1, "Charging": 2, "Complete": 2}
    # Nothing stored, nothing changed, nothing sent; no entity ids or coordinates returned.
    assert store.sessions == stored_before
    assert _snapshot(hass) == before
    assert not calls
    text = str(result)
    for secret in ("sensor.", "device_tracker", "latitude", "longitude", "gps"):
        assert secret not in text


async def test_dry_run_duplicates_and_cut_at_first_live(
    recorder_mock, hass: HomeAssistant, zone, freezer
) -> None:
    """A stored manual session overlaps -> duplicate_of. End cut at the first live session keeps
    a session that ended inside merge_gap before it; one charging at the cut is not returned."""
    _history(hass, freezer)
    late = DAY1 + timedelta(days=5)
    _at(hass, freezer, late, power=7000, status="Charging", where=OFFICE)
    _at(hass, freezer, late + timedelta(minutes=30), power=0, status="Complete")
    live_start = late + timedelta(minutes=35)  # 5 min after: inside merge_gap (15 min)
    _at(hass, freezer, live_start + timedelta(hours=2), power=7000, status="Charging")
    entry, vehicle = await _setup(hass, freezer)
    store = entry.runtime_data.store
    manual = Session(start=DAY1 + timedelta(minutes=30), end=DAY1 + timedelta(minutes=40))
    manual.flags |= {SessionFlag.IMPORTED, SessionFlag.MANUAL}
    live = Session(start=live_start, end=live_start + timedelta(hours=3))
    store.sessions[:] = [StoredSession(VEHICLE_ID, manual), StoredSession(VEHICLE_ID, live)]

    result = await _dry_run(hass, entry, vehicle)

    assert result["end"] == live_start.isoformat()
    starts = [s["start"] for s in result["sessions"]]
    assert len(starts) == 3
    assert result["sessions"][0]["duplicate_of"] == manual.session_id
    assert result["sessions"][2]["energy_kwh"] == pytest.approx(3.5, abs=0.05)
    assert result["totals"]["duplicates"] == 1
    assert result["totals"]["new"] == 2

    # End cut inside a charge: that session is open at the cut and is not returned.
    store.sessions[1].session.start = late + timedelta(minutes=20)
    result = await _dry_run(hass, entry, vehicle)
    assert len(result["sessions"]) == 2


async def test_dry_run_restart_is_a_gap(recorder_mock, hass: HomeAssistant, zone, freezer) -> None:
    """A homeassistant_stop event in a charge: the downtime is a gap, not energy."""
    _at(hass, freezer, DAY1, power=0, status="Idle", where=OFFICE)
    _at(hass, freezer, DAY1 + timedelta(minutes=5), power=7000, status="Charging")
    freezer.move_to(DAY1 + timedelta(minutes=35))
    hass.bus.async_fire("homeassistant_stop")
    await hass.async_block_till_done()
    _at(hass, freezer, DAY1 + timedelta(minutes=95), power=6999)
    _at(hass, freezer, DAY1 + timedelta(minutes=125), power=0, status="Complete")
    entry, vehicle = await _setup(hass, freezer)

    result = await _dry_run(hass, entry, vehicle)

    (s,) = result["sessions"]
    assert "gaps" in s["flags"]
    assert s["energy_kwh"] < 8  # about 2 x 30 min of 7 kW, never the 1 h of downtime
    assert result["totals"]["with_gaps"] == 1
    assert result["periods"][0]["restarts"] == 1


async def test_dry_run_errors(recorder_mock, hass: HomeAssistant, zone, freezer) -> None:
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    cases = [
        ({"start": date(2026, 11, 1)}, "history_not_available"),
        ({"start": date(2026, 11, 12), "end": date(2026, 11, 11)}, "end_before_start"),
        (
            {
                "periods": [
                    PERIOD | {"to": DAY1 + timedelta(days=3)},
                    PERIOD | {"from": DAY1 + timedelta(days=2)},
                ]
            },
            "period_overlap",
        ),
        ({"vehicle": "nope"}, "unknown_vehicle"),
        ({"start": date(2026, 11, 10), "end": date(2027, 12, 31)}, "span_too_long"),
    ]
    for data, key in cases:
        with pytest.raises(ServiceValidationError) as err:
            await _dry_run(hass, entry, data.pop("vehicle", vehicle), **data)
        assert err.value.translation_key == key
        if key == "history_not_available":
            assert err.value.translation_placeholders["oldest"] == "2026-11-10"  # local date
    async with entry.runtime_data.import_lock:
        with pytest.raises(ServiceValidationError) as err:
            await _dry_run(hass, entry, vehicle)
    assert err.value.translation_key == "import_in_progress"
    # Only the known roles: any other entity key is refused by the schema.
    with pytest.raises(vol.Invalid):
        await _dry_run(hass, entry, vehicle, periods=[PERIOD | {"other_entity": "sensor.x"}])
    # Domain per role.
    bad = [
        {"power_entity": "light.lamp"},
        {"status_entity": "device_tracker.car"},
        {"soc_entity": "binary_sensor.x"},
        {"tracker_entity": "sensor.car_location"},
    ]
    for item in bad:
        with pytest.raises(vol.Invalid):
            await _dry_run(hass, entry, vehicle, periods=[PERIOD | item])
    await _dry_run(hass, entry, vehicle, periods=[PERIOD | {"tracker_entity": "person.driver"}])
    # A live session before the start date: nothing left to read.
    early = DAY1 - timedelta(days=1)
    live = Session(start=early, end=early + timedelta(hours=1))
    entry.runtime_data.store.sessions[:] = [StoredSession(VEHICLE_ID, live)]
    with pytest.raises(ServiceValidationError) as err:
        await _dry_run(hass, entry, vehicle)
    assert err.value.translation_key == "no_range_before_live"


async def test_two_periods_old_vocabulary(recorder_mock, hass: HomeAssistant, zone, freezer):
    """Old source with other status words, then the new source: same charge, one session."""
    old_status = "sensor.old_car_status"
    switch = DAY1 + timedelta(minutes=40)
    _at(hass, freezer, DAY1, power=0, where=OFFICE)
    freezer.move_to(DAY1 + timedelta(minutes=10))
    hass.states.async_set(old_status, "In progress")
    _at(hass, freezer, DAY1 + timedelta(minutes=10), power=7000)
    _at(hass, freezer, switch, status="Charging")
    _at(hass, freezer, DAY1 + timedelta(minutes=70), power=0, status="Complete")
    entry, vehicle = await _setup(hass, freezer)
    periods = [
        PERIOD | {"to": switch, "status_entity": old_status, "charging_values": ["In progress"]},
        PERIOD | {"from": switch},
    ]
    result = await _dry_run(hass, entry, vehicle, periods=periods)
    (s,) = result["sessions"]
    assert s["energy_kwh"] == pytest.approx(7, abs=0.05)
    assert result["periods"][0]["vocabulary"]["status"] == {"In progress": 1}


async def test_vocabulary_capped_and_chunk_boundary(
    recorder_mock, hass: HomeAssistant, zone, freezer
) -> None:
    """At most 20 values of 32 chars; attribute-only rows not counted; a charge across the
    7-day chunk boundary (a row exactly at it) is one session."""
    _at(hass, freezer, DAY1, power=0, status="Idle", where=OFFICE)
    for i in range(25):
        _at(
            hass, freezer, DAY1 + timedelta(hours=1, minutes=i), status=f"state {i:02d} " + "x" * 40
        )
    freezer.move_to(DAY1 + timedelta(hours=2))
    hass.states.async_set(STATUS, "Idle")
    hass.states.async_set(STATUS, "Idle", {"note": "attribute-only change"})
    boundary = DAY1 + timedelta(days=7)
    _at(hass, freezer, boundary - timedelta(minutes=10), power=7000)
    _at(hass, freezer, boundary, status="Charging")
    _at(hass, freezer, boundary + timedelta(minutes=50), power=0, status="Complete")
    entry, vehicle = await _setup(hass, freezer)

    result = await _dry_run(hass, entry, vehicle)

    status = result["periods"][0]["vocabulary"]["status"]
    assert len(status) == 20
    assert all(len(k) <= 32 for k in status)
    assert status["Idle"] == 2  # the start row and one change; not the attribute-only row
    assert result["periods"][0]["vocabulary_truncated"] is True
    (s,) = result["sessions"]
    assert s["energy_kwh"] == pytest.approx(7, abs=0.05)
    assert s["location_id"] == LOCATION_ID


class _Counted:
    """Tracker fix that counts reads of ``ts`` (cost of the merge pass)."""

    reads = 0

    def __init__(self, ts: datetime, lat: float | None = None) -> None:
        self._ts, self.state, self.lat, self.lon, self.acc = ts, "not_home", lat, lat, 0

    @property
    def ts(self) -> datetime:
        _Counted.reads += 1
        return self._ts


def test_tracker_fixes_linear() -> None:
    """One merge pass: cost grows with rows + sessions, not rows x sessions."""
    rows = [_Counted(DAY1 + timedelta(minutes=i)) for i in range(20_000)]  # no coordinates
    rows[85] = _Counted(rows[85]._ts, lat=1.0)
    sessions = [
        Session(start=DAY1 + timedelta(minutes=40 * k), end=DAY1 + timedelta(minutes=40 * k + 10))
        for k in range(500)
    ]
    _Counted.reads = 0
    fixes = tracker_fixes(rows, sessions, set())
    assert _Counted.reads <= 3 * (len(rows) + len(sessions))
    assert fixes[2] is rows[85]  # session 80..90 min: first row with coordinates
    assert fixes[1] is None  # no row with coordinates in 40..50 min


async def test_no_tracker_in_period_is_unknown(
    recorder_mock, hass: HomeAssistant, zone, freezer
) -> None:
    """Period A has a tracker, period B has none: a session in B never takes A's fix."""
    switch = DAY1 + timedelta(hours=3)
    _at(hass, freezer, DAY1, power=0, status="Idle", where=OFFICE)
    _at(hass, freezer, DAY1 + timedelta(minutes=10), power=7000, status="Charging")
    _at(hass, freezer, DAY1 + timedelta(minutes=40), power=0, status="Complete")
    _at(hass, freezer, switch + timedelta(minutes=10), power=7000, status="Charging")
    _at(hass, freezer, switch + timedelta(minutes=40), power=0, status="Complete")
    entry, vehicle = await _setup(hass, freezer)
    no_tracker = {k: v for k, v in PERIOD.items() if k != "tracker_entity"}
    periods = [PERIOD | {"to": switch}, no_tracker | {"from": switch}]

    result = await _dry_run(hass, entry, vehicle, periods=periods)

    assert [s["location_id"] for s in result["sessions"]] == [LOCATION_ID, "unknown"]
    # select is a status/plug domain.
    await _dry_run(hass, entry, vehicle, periods=[PERIOD | {"status_entity": "select.mode"}])


def _imported_notes(hass: HomeAssistant) -> list[dict]:
    return [
        n
        for n in hass.data.get("persistent_notification", {}).values()
        if n["notification_id"].startswith(f"{DOMAIN}_import")
    ]


async def test_real_import_stores_new_and_notifies_once(
    recorder_mock, hass: HomeAssistant, zone, freezer
) -> None:
    """dry_run false: new sessions stored (imported, price_today), saved at once; sensors still;
    one push to the meter target; a second import adds nothing and counts duplicates.
    The vehicle totals count the imported sessions, as the location totals do."""
    calls = []
    hass.services.async_register("notify", "mobile_app_phone", calls.append)
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer, meter_entry(notify_target="mobile_app_phone"))
    store = entry.runtime_data.store
    before = _snapshot(hass)
    saves = []
    real_save = store.async_save

    async def save() -> None:
        saves.append(len(store.sessions))
        await real_save()

    store.async_save = save

    result = await _dry_run(hass, entry, vehicle, dry_run=False)
    await hass.async_block_till_done()

    assert result["dry_run"] is False
    assert result["totals"]["new"] == 2
    assert saves == [2]  # one save, after all the adds
    office, away = store.sessions
    assert (office.session.location_id, away.session.location_id) == (LOCATION_ID, "other")
    for rec, price in ((office, "0.16"), (away, "0.45")):
        flags = rec.session.flags
        assert {SessionFlag.IMPORTED, SessionFlag.PRICE_TODAY} <= flags
        assert rec.price_per_kwh == Decimal(price)
        assert rec.session.cost is not None
        assert not rec.session.segments
    assert SessionFlag.NO_SOC not in office.session.flags
    # kWh per UTC hour (plan 02, 6.1), for slice 5: 3 decimals, the hours add up to the energy.
    assert list(office.hours) == [
        (DAY1 + timedelta(hours=h)).isoformat() for h in (0, 1)
    ]  # 08:10-09:10 UTC
    assert len(away.hours) == 1
    for rec in (office, away):
        assert sum(Decimal(v) for v in rec.hours.values()) == rec.session.energy_kwh.quantize(KWH)
        assert all(Decimal(v).as_tuple().exponent == -3 for v in rec.hours.values())
        assert StoredSession.from_dict(rec.to_dict()).hours == rec.hours
    assert (
        StoredSession.from_dict(StoredSession(VEHICLE_ID, Session(start=DAY1)).to_dict()).hours
        is None
    )
    assert result["sessions"][0]["cost"] == pytest.approx(7 * 0.16, abs=0.02)
    assert _snapshot(hass) == before  # session and meter sensors (and last_reset) do not move
    assert _month(hass) == pytest.approx((7, 7 * 0.16, 1), abs=0.05)  # office only, all sources
    counted = (10.5, 7 * 0.16 + 3.5 * 0.45)  # office and away
    assert _totals(hass) == pytest.approx(counted * 2, abs=0.05)
    assert len(calls) == 1
    message = calls[0].data["message"]
    assert message.startswith("2 ")
    assert "10.5 kWh" in message
    for secret in ("Office", "office", "2026", "sensor.", "zone."):
        assert secret not in str(calls[0].data)
    assert not _imported_notes(hass)

    again = await _dry_run(hass, entry, vehicle, dry_run=False)
    await hass.async_block_till_done()
    assert (again["totals"]["new"], again["totals"]["duplicates"]) == (0, 2)
    assert len(store.sessions) == 2
    assert _snapshot(hass) == before
    assert _month(hass) == pytest.approx((7, 7 * 0.16, 1), abs=0.05)  # no double count
    assert _totals(hass) == pytest.approx(counted * 2, abs=0.05)
    # Nothing new: the summary goes to the targets of the duplicates' locations.
    assert len(calls) == 2
    assert calls[1].data["message"].startswith("0 ")
    assert not _imported_notes(hass)


async def test_real_import_save_error_rolls_back(
    recorder_mock, hass: HomeAssistant, zone, freezer
) -> None:
    """A failed save removes the records just added; no notification."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    store = entry.runtime_data.store

    async def fail() -> None:
        raise OSError("disk full")

    real_save, store.async_save = store.async_save, fail
    with pytest.raises(OSError, match="disk full"):
        await _dry_run(hass, entry, vehicle, dry_run=False)
    store.async_save = real_save  # the unload at teardown saves
    await hass.async_block_till_done()
    assert store.sessions == []
    assert not _imported_notes(hass)


def test_session_hours_never_negative() -> None:
    """Rounded running sums: every hour has 3 decimals, is >= 0, and they add up to q(energy)."""
    start = datetime(2026, 11, 1, tzinfo=dt_util.UTC)
    end = start + timedelta(hours=6, milliseconds=500)
    power = Decimal("7.4567")
    seg = EnergySegment(start, end, power)
    energy = power * Decimal("6.000138888888888888888888889")
    hours = session_hours(Session(start=start, end=end, energy_kwh=energy, segments=[seg]))
    assert len(hours) == 7
    values = [Decimal(v) for v in hours.values()]
    assert all(v >= 0 and v.as_tuple().exponent == -3 for v in values)
    assert sum(values) == energy.quantize(KWH)


async def test_real_import_without_target_is_persistent(
    recorder_mock, hass: HomeAssistant, zone, freezer
) -> None:
    """No notify target: one persistent notification with the counts. A dry run sends none."""
    _history(hass, freezer)
    entry, vehicle = await _setup(hass, freezer)
    await _dry_run(hass, entry, vehicle)
    await hass.async_block_till_done()
    assert not _imported_notes(hass)

    await _dry_run(hass, entry, vehicle, dry_run=False)
    await hass.async_block_till_done()
    (note,) = _imported_notes(hass)
    assert "10.5 kWh" in note["message"]
    assert len(entry.runtime_data.store.sessions) == 2
