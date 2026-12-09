"""Actions (plan 01, section 4): get_sessions and the meter reading actions (slice 2)."""

from __future__ import annotations

import dataclasses
import itertools
import logging
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import voluptuous as vol
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import service
from homeassistant.util import dt as dt_util
from sqlalchemy.exc import SQLAlchemyError

from . import backfill
from .access import require_admin
from .backfill import session_hours
from .const import DOMAIN, LOCATION_OTHER, LOCATION_UNKNOWN, SUBENTRY_LOCATION
from .engine.costs import to_cents
from .engine.meter import MeterError, ReadingKind, month_summary, to_markdown, to_tsv
from .engine.models import EnergySource, Session, SessionFlag, counts, session_source, to_utc
from .importer import (
    FIELD_DOMAINS,
    MAX_DAYS,
    ROLE_FIELDS,
    TRACKER_FIELD,
    PeriodSpec,
    first_live_start,
    import_response,
    notify_import,
    oldest_state,
    period_config,
    read_history,
    replay,
)
from .meter import ISSUE_PREFIX, MeterLocation, check_dict
from .runtime import EvConfigEntry, EvRuntime, VehicleRuntime, month_start
from .store import StoredSession

_LOGGER = logging.getLogger(__name__)

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_VEHICLE = "vehicle"
ATTR_LOCATION = "location"
ATTR_START = "start"
ATTR_END = "end"
ATTR_LIMIT = "limit"
ATTR_INCLUDE_IMPORTED = "include_imported"

GET_SESSIONS_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(ATTR_VEHICLE): cv.string,
        vol.Optional(ATTR_LOCATION): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional(ATTR_START): cv.date,
        vol.Optional(ATTR_END): cv.date,
        vol.Optional(ATTR_LIMIT): vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Optional(ATTR_INCLUDE_IMPORTED, default=True): cv.boolean,
    }
)


def _local_midnight(day: date) -> datetime:
    return dt_util.as_utc(datetime.combine(day, time(), tzinfo=dt_util.get_default_time_zone()))


def _vehicle_id(hass: HomeAssistant, runtime: EvRuntime, device_id: str) -> str:
    device = dr.async_get(hass).async_get(device_id)
    ids = {i for d, i in device.identifiers if d == DOMAIN} if device else set()
    match = ids & runtime.vehicles.keys()
    if not match:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unknown_vehicle")
    return match.pop()


def _location_ids(runtime: EvRuntime, names: list[str]) -> set[str]:
    """Location ids from device ids, ids or names (case-insensitive); ``other`` / ``unknown``."""
    by_key = {LOCATION_OTHER: LOCATION_OTHER, LOCATION_UNKNOWN: LOCATION_UNKNOWN}
    for device in dr.async_entries_for_config_entry(
        dr.async_get(runtime.hass), runtime.entry.entry_id
    ):
        for domain, sid in device.identifiers:
            if domain == DOMAIN and sid in runtime.subentries(SUBENTRY_LOCATION):
                by_key[device.id] = sid
    for sid, sub in runtime.subentries(SUBENTRY_LOCATION).items():
        by_key[sid.casefold()] = sid
        by_key[sub.title.casefold()] = sid
    out = set()
    for name in names:
        if (sid := by_key.get(name.casefold())) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_location",
                translation_placeholders={"location": name},
            )
        out.add(sid)
    return out


def _money(value: Decimal | None) -> float | None:
    return None if value is None else float(to_cents(value))


def session_row(runtime: EvRuntime, rec: StoredSession, currency: str) -> dict[str, Any]:
    """One session in the get_sessions response (prototype M shape)."""
    s = rec.session
    vehicle = runtime.vehicles.get(rec.vehicle_id)
    meter = runtime.meters.get(s.location_id or "")
    return {
        "session_id": s.session_id,
        "vehicle": vehicle.name if vehicle else rec.vehicle_id,
        "start": s.start.isoformat(),
        "end": None if s.end is None else s.end.isoformat(),
        "energy_kwh": float(round(s.energy_kwh, 3)),
        "soc_start": s.soc_start,
        "soc_end": s.soc_end,
        "location_id": s.location_id,
        "location": runtime.location_name(s.location_id),
        "tariff_split": {k: float(round(v, 3)) for k, v in s.tariff_split.items()},
        "cost": None if s.cost is None else _money(s.cost.total),
        "currency": currency,
        "energy_source": s.energy_source.value,
        "gaps_min": float(round(s.gaps_min, 1)),
        "flags": sorted(s.flags),
        "source": session_source(s),
        "meter": None if meter is None else meter.meter_object(rec),
    }


async def _get_sessions(call: ServiceCall) -> ServiceResponse:
    hass = call.hass
    entry: EvConfigEntry = service.async_get_config_entry(
        hass, DOMAIN, call.data[ATTR_CONFIG_ENTRY_ID]
    )
    runtime = entry.runtime_data
    start, end = call.data.get(ATTR_START), call.data.get(ATTR_END)
    if start and end and end < start:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="end_before_start")
    records = runtime.store.query(
        vehicle_id=_vehicle_id(hass, runtime, call.data[ATTR_VEHICLE])
        if ATTR_VEHICLE in call.data
        else None,
        location_ids=_location_ids(runtime, call.data[ATTR_LOCATION])
        if ATTR_LOCATION in call.data
        else None,
        start=_local_midnight(start) if start else None,
        end=_local_midnight(end + timedelta(days=1)) if end else None,  # end date is inclusive
        live_only=not call.data[ATTR_INCLUDE_IMPORTED],
    )
    if limit := call.data.get(ATTR_LIMIT):
        records = records[-limit:]
    currency = hass.config.currency
    sessions = [session_row(runtime, r, currency) for r in records]
    counted = [r for r in records if counts(r.session)]  # rows list all; totals skip implausible
    cost = sum((r.session.cost.total for r in counted if r.session.cost), Decimal(0))
    return {
        "sessions": sessions,
        "totals": {
            "sessions": len(counted),
            "energy_kwh": float(round(sum((r.session.energy_kwh for r in counted), Decimal(0)), 3)),
            "cost": _money(cost),
            "currency": currency,
        },
    }


# ---------------------------------------------------------------------------- meter readings
ATTR_KIND = "kind"
ATTR_VALUE = "value_kwh"
ATTR_SESSION_ID = "session_id"
ATTR_READING_ID = "reading_id"
ATTR_DATETIME = "datetime"
ATTR_NOTE = "note"
ATTR_METER_SWAP = "meter_swap"
ATTR_START_READING = "start_reading"
ATTR_END_READING = "end_reading"
ATTR_ACCEPT = "accept"
ATTR_MONTH = "month"
ATTR_FORMAT = "format"
ATTR_DECIMAL_SEP = "decimal_separator"

def _decimal(value: Any) -> Decimal:
    """UI floats via str (no binary noise); range and decimals: MeterLocation (clean_kwh)."""
    return Decimal(str(value))


_KWH = vol.Coerce(_decimal)
_ENTRY = {vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string}
_READING_FIELDS = {
    vol.Optional(ATTR_DATETIME): cv.datetime,
    vol.Optional(ATTR_NOTE): cv.string,
    vol.Optional(ATTR_METER_SWAP): cv.boolean,
}
ADD_SCHEMA = vol.Schema(
    _ENTRY
    | _READING_FIELDS
    | {
        vol.Required(ATTR_LOCATION): cv.string,
        vol.Required(ATTR_KIND): vol.In([k.value for k in ReadingKind]),
        vol.Required(ATTR_VALUE): _KWH,
        vol.Optional(ATTR_SESSION_ID): cv.string,
    }
)
EDIT_SCHEMA = vol.Schema(
    _ENTRY
    | _READING_FIELDS
    | {vol.Required(ATTR_READING_ID): cv.string, vol.Optional(ATTR_VALUE): _KWH}
)
DELETE_SCHEMA = vol.Schema(_ENTRY | {vol.Required(ATTR_READING_ID): cv.string})
SET_SESSION_SCHEMA = vol.Schema(
    _ENTRY
    | {
        vol.Required(ATTR_SESSION_ID): cv.string,
        vol.Optional(ATTR_START_READING): _KWH,
        vol.Optional(ATTR_END_READING): _KWH,
        vol.Optional(ATTR_ACCEPT): cv.boolean,
    }
)
EXPORT_SCHEMA = vol.Schema(
    _ENTRY
    | {
        vol.Required(ATTR_LOCATION): cv.string,
        vol.Optional(ATTR_MONTH): cv.matches_regex(r"^\d{4}-(0[1-9]|1[0-2])$"),
        vol.Optional(ATTR_FORMAT, default="rows"): vol.In(["rows", "tsv", "markdown"]),
        vol.Optional(ATTR_DECIMAL_SEP): vol.In([".", ","]),
    }
)


def _error(key: str, **placeholders: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=key, translation_placeholders=placeholders
    )


def _runtime(call: ServiceCall) -> EvRuntime:
    entry: EvConfigEntry = service.async_get_config_entry(
        call.hass, DOMAIN, call.data[ATTR_CONFIG_ENTRY_ID]
    )
    return entry.runtime_data


def _meter(runtime: EvRuntime, location: str) -> MeterLocation:
    (sid,) = _location_ids(runtime, [location])
    if (meter := runtime.meters.get(sid)) is None:
        raise _error("not_meter_location")
    return meter


def _reading(runtime: EvRuntime, reading_id: str) -> tuple[MeterLocation, Any]:
    reading = runtime.store.reading(reading_id)
    meter = runtime.meters.get(reading.location_id) if reading else None
    if reading is None or meter is None:
        raise _error("unknown_reading")
    return meter, reading


def _ts(call: ServiceCall) -> datetime | None:
    """A naive UI date / time is local time (finding 2)."""
    ts = call.data.get(ATTR_DATETIME)
    return None if ts is None else dt_util.as_utc(ts)


def _check(meter: MeterLocation, session_id: str | None) -> dict[str, Any] | None:
    return check_dict(meter.check(session_id) if session_id else None)


async def _add_meter_reading(call: ServiceCall) -> ServiceResponse:
    await require_admin(call.hass, call.context)
    runtime = _runtime(call)
    meter = _meter(runtime, call.data[ATTR_LOCATION])
    try:
        reading, warnings = meter.add_reading(
            ReadingKind(call.data[ATTR_KIND]),
            call.data[ATTR_VALUE],
            session_id=call.data.get(ATTR_SESSION_ID),
            ts=_ts(call),
            note=call.data.get(ATTR_NOTE, ""),
            meter_swap=call.data.get(ATTR_METER_SWAP, False),
        )
    except MeterError as err:
        raise _error(err.key) from err
    return {
        "reading_id": reading.reading_id,
        "session_id": reading.session_id,
        "warnings": warnings,
        "check": _check(meter, reading.session_id),
    }


async def _edit_meter_reading(call: ServiceCall) -> ServiceResponse:
    await require_admin(call.hass, call.context)
    runtime = _runtime(call)
    meter, reading = _reading(runtime, call.data[ATTR_READING_ID])
    try:
        warnings = meter.edit_reading(
            reading,
            value_kwh=call.data.get(ATTR_VALUE),
            ts=_ts(call),
            note=call.data.get(ATTR_NOTE),
            meter_swap=call.data.get(ATTR_METER_SWAP),
        )
    except MeterError as err:
        raise _error(err.key) from err
    return {"warnings": warnings, "check": _check(meter, reading.session_id)}


async def _delete_meter_reading(call: ServiceCall) -> None:
    await require_admin(call.hass, call.context)
    runtime = _runtime(call)
    meter, reading = _reading(runtime, call.data[ATTR_READING_ID])
    meter.delete_reading(reading)


async def _set_session_meter(call: ServiceCall) -> ServiceResponse:
    await require_admin(call.hass, call.context)
    runtime = _runtime(call)
    sid = call.data[ATTR_SESSION_ID]
    rec = runtime.store.session(sid)
    meter = runtime.meters.get(rec.session.location_id or "") if rec else None
    if rec is None or meter is None:
        raise _error("unknown_session")
    try:
        warnings = meter.set_session(
            sid, call.data.get(ATTR_START_READING), call.data.get(ATTR_END_READING)
        )
        if call.data.get(ATTR_ACCEPT):
            meter.accept(sid)
    except MeterError as err:
        raise _error(err.key) from err
    return {"warnings": warnings, "status": meter.status(rec), "check": _check(meter, sid)}


def _month_range(month: str | None) -> tuple[datetime, datetime]:
    today = dt_util.now().date()
    year, mon = map(int, month.split("-")) if month else (today.year, today.month)
    first = date(year, mon, 1)
    nxt = date(year + mon // 12, mon % 12 + 1, 1)
    return _local_midnight(first), _local_midnight(nxt)


async def _export_meter_readings(call: ServiceCall) -> ServiceResponse:
    """Rows of one meter location in one month; response only (decision 2026-11-27: no files)."""
    hass = call.hass
    runtime = _runtime(call)
    meter = _meter(runtime, call.data[ATTR_LOCATION])
    start, end = _month_range(call.data.get(ATTR_MONTH))
    rows = meter.rows(start, end)
    summary = month_summary(rows)
    currency = hass.config.currency
    response: dict[str, Any] = {
        "location": meter.name,
        "month": dt_util.as_local(start).strftime("%Y-%m"),
        "currency": currency,
        "rows": [r.to_dict() for r in rows],
        "summary": {
            "sessions": summary["sessions"],
            "meter_kwh": float(round(summary["meter_kwh"], 3)),
            "car_kwh": float(round(summary["car_kwh"], 3)),
            "losses_pct": None
            if summary["losses_pct"] is None
            else float(round(summary["losses_pct"], 1)),
            "cost": _money(summary["cost"]),
            "divergent": summary["divergent"],
            "to_complete": summary["to_complete"],
        },
    }
    if (fmt := call.data[ATTR_FORMAT]) != "rows":
        # Decision 7 and Q5: pt gives comma decimals and pt labels; other languages: point, en.
        lang = hass.config.language or "en"
        sep = call.data.get(ATTR_DECIMAL_SEP, "," if lang.startswith("pt") else ".")
        response["text"] = (to_tsv if fmt == "tsv" else to_markdown)(
            rows, decimal_sep=sep, lang=lang
        )
    return response


ATTR_WINDOW = "window_min"
MATCH_SCHEMA = vol.Schema(
    _ENTRY
    | {
        vol.Required(ATTR_LOCATION): cv.string,
        vol.Required(ATTR_START): cv.datetime,
        vol.Required(ATTR_END): cv.datetime,
        vol.Optional(ATTR_WINDOW, default=120): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=1440)
        ),
        vol.Optional("dry_run", default=True): cv.boolean,
    }
)


async def _match_meter_readings(call: ServiceCall) -> ServiceResponse:
    """Auto-match standalone readings to sessions (plan 02, section 8.2); dry run by default."""
    await require_admin(call.hass, call.context)
    meter = _meter(_runtime(call), call.data[ATTR_LOCATION])
    start, end = dt_util.as_utc(call.data[ATTR_START]), dt_util.as_utc(call.data[ATTR_END])
    if end <= start:
        raise _error("end_before_start")
    window = timedelta(minutes=call.data[ATTR_WINDOW])
    return meter.match(start, end, window, dry_run=call.data["dry_run"])


# ------------------------------------------------------------------------- manual session
ATTR_ENERGY = "energy_kwh"
ATTR_SOC_START = "soc_start"
ATTR_SOC_END = "soc_end"
_SOC = vol.All(vol.Coerce(float), vol.Range(min=0, max=100))
ADD_SESSION_SCHEMA = vol.Schema(
    _ENTRY
    | {
        vol.Required(ATTR_VEHICLE): cv.string,
        vol.Required(ATTR_START): cv.datetime,
        vol.Required(ATTR_END): cv.datetime,
        vol.Required(ATTR_ENERGY): vol.All(vol.Coerce(float), vol.Range(min=0.001, max=1000)),
        vol.Optional(ATTR_LOCATION): cv.string,
        vol.Optional(ATTR_SOC_START): _SOC,
        vol.Optional(ATTR_SOC_END): _SOC,
    }
)


def _priced(rec: StoredSession) -> tuple:
    """What ``relocate`` changes (the flags apart)."""
    s = rec.session
    return s.location_id, rec.price_per_kwh, s.cost, s.tariff_split


def _manual_location(runtime: EvRuntime, location: str | None) -> str:
    """Location device / name / id, ``other`` / ``unknown``, or a zone of today (Q7.4)."""
    if not location:
        return LOCATION_UNKNOWN
    if location.startswith("zone."):
        return runtime.location_for_zone(location)
    (sid,) = _location_ids(runtime, [location])
    return sid


async def _add_session(call: ServiceCall) -> ServiceResponse:
    """One manual past session (plan 02, section 9): flags imported + manual, no alerts."""
    await require_admin(call.hass, call.context)
    runtime = _runtime(call)
    vehicle_id = _vehicle_id(call.hass, runtime, call.data[ATTR_VEHICLE])
    start, end = dt_util.as_utc(call.data[ATTR_START]), dt_util.as_utc(call.data[ATTR_END])
    if end <= start:
        raise _error("end_before_start")
    if end > dt_util.utcnow():
        raise _error("session_in_future")
    soc_start, soc_end = call.data.get(ATTR_SOC_START), call.data.get(ATTR_SOC_END)
    if soc_start is not None and soc_end is not None and soc_end < soc_start:
        raise _error("soc_decrease")
    location_id = _manual_location(runtime, call.data.get(ATTR_LOCATION))
    vehicle = runtime.vehicles[vehicle_id]
    live = vehicle.detector.current_session()
    if runtime.store.overlapping(vehicle_id, start, end) or (
        live is not None and to_utc(live.start) < end
    ):
        raise _error("session_overlap")
    session = Session(
        start=start,
        end=end,
        energy_kwh=_decimal(call.data[ATTR_ENERGY]),
        soc_start=soc_start,
        soc_end=soc_end,
        location_id=location_id,
        energy_source=EnergySource.MANUAL,
        flags={SessionFlag.IMPORTED, SessionFlag.MANUAL},
    )
    if session.soc_start is None or session.soc_end is None:
        session.flags.add(SessionFlag.NO_SOC)
    price = runtime.session_price(session, location_id)  # Q7.8: no price history, today's price
    session.cost = vehicle.cost(session, price)
    if session.cost is not None:
        session.flags.add(SessionFlag.PRICE_TODAY)
    rec = StoredSession(vehicle_id, session, price, hours=session_hours(session))  # even spread
    # Not via VehicleRuntime._finish: no vehicle listeners, no meter requests, no push
    # (section 7); only the location entities update (month totals).
    await runtime.store.async_add_session_now(rec)
    backfill.async_write(runtime)
    runtime.async_notify()  # location month totals count manual sessions
    return {"session": session_row(runtime, rec, call.hass.config.currency)}


# ------------------------------------------------------------------------- recorder import
ATTR_PERIODS = "periods"
ATTR_DRY_RUN = "dry_run"
ATTR_MAX_KW = "max_kw"
ATTR_MAX_KW_OTHER = "max_kw_other"
_WORDS = vol.All(cv.ensure_list, [cv.string])
_MINUTES = vol.All(vol.Coerce(float), vol.Range(min=0, max=240))
PERIOD_SCHEMA = vol.Schema(  # only these roles: no other entity can be mapped
    {
        vol.Optional("from"): cv.datetime,
        vol.Optional("to"): cv.datetime,
        vol.Required("power_entity"): cv.entity_domain(FIELD_DOMAINS["power_entity"]),
        **{
            vol.Optional(f): cv.entity_domain(FIELD_DOMAINS[f])
            for f in ("status_entity", "plug_entity", "soc_entity")
        },
        # A fixed location for the period, or the tracker: never both.
        vol.Exclusive(TRACKER_FIELD, "location"): cv.entity_domain(FIELD_DOMAINS[TRACKER_FIELD]),
        vol.Exclusive(ATTR_LOCATION, "location"): cv.string,
        vol.Optional("charging_values"): _WORDS,
        vol.Optional("plug_connected"): _WORDS,
        vol.Optional("plug_disconnected"): _WORDS,
        vol.Optional("start_confirm_min"): _MINUTES,
        vol.Optional("end_after_min"): _MINUTES,
    }
)
IMPORT_SCHEMA = vol.Schema(
    _ENTRY
    | {
        vol.Required(ATTR_VEHICLE): cv.string,
        vol.Required(ATTR_START): cv.date,
        vol.Required(ATTR_END): cv.date,
        vol.Required(ATTR_PERIODS): vol.All(cv.ensure_list, vol.Length(min=1), [PERIOD_SCHEMA]),
        vol.Optional(ATTR_DRY_RUN, default=True): cv.boolean,
        vol.Optional(ATTR_MAX_KW, default=22): vol.All(_KWH, vol.Range(min=1, max=400)),
        vol.Optional(ATTR_MAX_KW_OTHER, default=250): vol.All(_KWH, vol.Range(min=1, max=1000)),
    }
)


def _specs(
    vehicle: VehicleRuntime, items: list[dict[str, Any]], start: datetime, end: datetime
) -> list[PeriodSpec]:
    """Periods clipped to ``[start, end)``, in time order; overlap is an error."""
    specs = []
    for item in items:
        lo = max(start, dt_util.as_utc(item.get("from", start)))
        hi = min(end, dt_util.as_utc(item.get("to", end)))
        if hi <= lo:
            continue  # outside the window
        entities = {role: item[f] for f, role in ROLE_FIELDS.items() if f in item}
        config = period_config(vehicle.detector.config, item)
        given = item.get(ATTR_LOCATION)
        location = None if given is None else _manual_location(vehicle.runtime, given)
        specs.append(PeriodSpec(lo, hi, entities, item.get(TRACKER_FIELD), config, location))
    specs.sort(key=lambda p: p.start)
    if any(b.start < a.end for a, b in itertools.pairwise(specs)):
        raise _error("period_overlap")
    return specs


async def _import_sessions(call: ServiceCall) -> ServiceResponse:
    """Recorder import (plan 02, sections 3-7). Dry run: stores nothing, sends nothing.

    Real import: the new sessions go to the Store (one save), duplicates are skipped; the vehicle
    and location totals count them; no session event, meter request or reminder; one summary
    notification.
    """
    await require_admin(call.hass, call.context)
    hass, runtime = call.hass, _runtime(call)
    vehicle = runtime.vehicles[_vehicle_id(hass, runtime, call.data[ATTR_VEHICLE])]
    first_day, last_day = call.data[ATTR_START], call.data[ATTR_END]
    if last_day < first_day:
        raise _error("end_before_start")
    if (last_day - first_day).days >= MAX_DAYS:
        raise _error("span_too_long", max_days=str(MAX_DAYS))
    if "recorder" not in hass.config.components:
        raise _error("recorder_not_running")
    from homeassistant.components.recorder import get_instance

    recorder = get_instance(hass)
    oldest = await recorder.async_add_executor_job(oldest_state, hass)
    if oldest is None or dt_util.as_local(oldest).date() > first_day:
        day = dt_util.as_local(oldest).date().isoformat() if oldest else "-"
        raise _error("history_not_available", oldest=day)
    start = _local_midnight(first_day)
    end = min(_local_midnight(last_day + timedelta(days=1)), dt_util.utcnow())
    if (live := first_live_start(vehicle)) is not None:
        end = min(end, live)  # never compete with live data (section 5.2)
    if end <= start:
        raise _error("no_range_before_live")
    specs = _specs(vehicle, call.data[ATTR_PERIODS], start, end)
    if runtime.import_lock.locked():
        raise _error("import_in_progress")
    async with runtime.import_lock:
        history = await recorder.async_add_executor_job(read_history, hass, specs, start, end)
        zones = {s.object_id for s in hass.states.async_all("zone")}
        result = await hass.async_add_executor_job(replay, specs, history, end, zones)
        currency = hass.config.currency
        dry_run = call.data[ATTR_DRY_RUN]
        response, new, existing, moves = import_response(
            hass,
            runtime,
            vehicle,
            result,
            (start, end),
            lambda r: session_row(runtime, r, currency),
            dry_run=dry_run,
            limits=(call.data[ATTR_MAX_KW], call.data[ATTR_MAX_KW_OTHER]),
        )
        if dry_run:
            return response
        for rec in new:  # overlap was checked inside the lock: no other import runs
            runtime.store.add_session(rec, save=False)
        moved = [runtime.store.session(sid) for sid in moves]
        undo = []  # (record, values before, values set here, price_today added here)
        for rec in moved:  # stored at "unknown", in a period with a location: moved now
            old = _priced(rec)
            had = SessionFlag.PRICE_TODAY in rec.session.flags
            runtime.relocate(rec, moves[rec.session.session_id])
            new_values = _priced(rec)
            added = not had and SessionFlag.PRICE_TODAY in rec.session.flags
            undo.append((rec, old, new_values, added))
        for rec in existing:  # stored before the check existed: flagged now
            rec.session.flags.add(SessionFlag.IMPLAUSIBLE)
        # Before the undo: the series of the new locations too.
        touched = {
            sid
            for rec in new + existing + moved
            for sid in backfill.session_series(runtime.entry, rec)
        }
        try:
            await runtime.store.async_save()
        except BaseException:
            added = {id(r) for r in new}  # not saved: take them out again
            runtime.store.sessions = [r for r in runtime.store.sessions if id(r) not in added]
            for rec in existing:
                rec.session.flags.discard(SessionFlag.IMPLAUSIBLE)
            for rec, old, set_here, added_flag in undo:  # only what this call changed
                if _priced(rec) != set_here:
                    continue  # changed during the save: kept, with the price it has
                s = rec.session
                s.location_id, rec.price_per_kwh, s.cost, s.tariff_split = old
                if added_flag:
                    rec.session.flags.discard(SessionFlag.PRICE_TODAY)
            # A write during the save (a live session ended) saw the change: rebuild without it.
            backfill.async_clear(hass, sorted(touched))
            backfill.async_write(runtime)
            runtime.async_notify()  # the month totals counted the moves
            raise
        # A flagged stored session leaves its hours: clear them first, or a write keeps them.
        series = {sid for rec in existing for sid in backfill.session_series(runtime.entry, rec)}
        backfill.async_clear(hass, sorted(series))
        backfill.async_write(runtime)  # rebuilt from the Store: a second import gives the same rows
    runtime.async_notify()  # location month totals count imported sessions
    # Targets of the new sessions' locations; with nothing new, of the duplicates' locations.
    locations = {r.session.location_id or "" for r in new} or {
        i["location_id"] or "" for i in response["sessions"]
    }
    notify_import(hass, runtime, response["totals"], locations)
    return response


DELETE_SESSION_SCHEMA = vol.Schema(
    _ENTRY
    | {
        vol.Required(ATTR_SESSION_ID): cv.string,
        vol.Optional(ATTR_DRY_RUN, default=True): cv.boolean,
    }
)


async def _delete_session(call: ServiceCall) -> ServiceResponse:
    """Delete one imported or manual session; its meter readings become standalone again.

    The vehicle and location series are cleared and rebuilt from the Store: an hour that only
    this session filled has no row in a rebuild, so a plain write would keep its old value.
    """
    await require_admin(call.hass, call.context)
    runtime, sid = _runtime(call), call.data[ATTR_SESSION_ID]
    store = runtime.store
    if (rec := store.session(sid)) is None:
        raise _error("session_not_found")
    if SessionFlag.IMPORTED not in rec.session.flags:
        raise _error("session_is_live")  # live sessions are the detector's record
    if runtime.import_lock.locked():
        raise _error("import_in_progress")
    linked = [r for r in store.meter_readings if r.session_id == sid]
    series = backfill.session_series(runtime.entry, rec)
    response = {
        "dry_run": call.data[ATTR_DRY_RUN],
        "session": session_row(runtime, rec, call.hass.config.currency),
        "readings": [
            {
                "reading_id": r.reading_id,
                "ts": dt_util.as_local(r.ts).isoformat(),
                "value_kwh": float(r.value_kwh),
                "kind": r.kind.value,
            }
            for r in linked
        ],
        "statistics": series,
    }
    if response["dry_run"]:
        return response
    store.sessions.remove(rec)
    freed: dict[str, tuple[Any, Any]] = {}  # reading id: (linked, standalone)
    for i, r in enumerate(store.meter_readings):
        if r.session_id == sid:
            store.meter_readings[i] = dataclasses.replace(
                r, kind=ReadingKind.STANDALONE, session_id=None
            )
            freed[r.reading_id] = (r, store.meter_readings[i])
    # Clear and full write are queued (FIFO in the recorder) before the save can be cancelled:
    # the series always match the sessions in memory. A rebuild at setup only writes.
    backfill.async_clear(call.hass, series)
    backfill.async_write(runtime)
    try:
        await store.async_save()
    except BaseException:  # not saved (cancel included): undo this delete only, rebuild again
        store.add_session(rec, save=False)  # what changed during the await stays
        for i, r in enumerate(store.meter_readings):
            if (pair := freed.pop(r.reading_id, None)) is None:
                continue
            if r is pair[1]:
                store.meter_readings[i] = pair[0]
            else:
                _LOGGER.debug("Undo of delete: reading %s edited meanwhile, kept", r.reading_id)
        for reading_id in freed:
            _LOGGER.debug("Undo of delete: reading %s removed meanwhile", reading_id)
        backfill.async_clear(call.hass, series)
        backfill.async_write(runtime)
        raise
    # Saved: only now drop the pushes and the Repairs issue (nothing here to undo).
    meter = runtime.meters.get(rec.session.location_id or "")
    if meter is not None:
        meter.clear_pushes(sid)
    for tag in [t for t, info in store.notifications.items() if info.get("session_id") == sid]:
        del store.notifications[tag]  # a location that is no longer a meter: no target
    ir.async_delete_issue(call.hass, DOMAIN, ISSUE_PREFIX + sid)  # from an older version
    if meter is not None:
        meter.changed(None)  # saves the tags; persistent notification and entities
    else:
        store.schedule_save()
        runtime.async_notify()
    return response


ACCEPT_SESSION_SCHEMA = vol.Schema(_ENTRY | {vol.Required(ATTR_SESSION_ID): cv.string})


async def _accept_session(call: ServiceCall) -> ServiceResponse:
    """Accept an implausible imported session: it counts again and is never flagged again."""
    await require_admin(call.hass, call.context)
    runtime, sid = _runtime(call), call.data[ATTR_SESSION_ID]
    store = runtime.store
    if (rec := store.session(sid)) is None:
        raise _error("session_not_found")
    flags = rec.session.flags
    if SessionFlag.IMPLAUSIBLE not in flags:
        raise _error("session_not_implausible")
    if runtime.import_lock.locked():
        raise _error("import_in_progress")
    flags.discard(SessionFlag.IMPLAUSIBLE)
    flags.add(SessionFlag.CONFIRMED)
    try:
        await store.async_save()
    except BaseException:  # not saved (cancel included): as it was
        flags.discard(SessionFlag.CONFIRMED)
        flags.add(SessionFlag.IMPLAUSIBLE)
        # A write during the save saw it accepted: rebuild its series without it.
        backfill.async_clear(call.hass, backfill.session_series(runtime.entry, rec))
        backfill.async_write(runtime)
        raise
    backfill.async_write(runtime)  # its hours come back; later sums grow
    runtime.async_notify()
    return {"session": session_row(runtime, rec, call.hass.config.currency)}


SET_SESSION_COST_SCHEMA = vol.Schema(
    _ENTRY
    | {
        vol.Required(ATTR_SESSION_ID): cv.string,
        vol.Required("cost"): vol.All(vol.Coerce(float), vol.Range(min=0, max=1_000_000)),
    }
)


async def _set_session_cost(call: ServiceCall) -> ServiceResponse:
    """Overwrite the cost of any stored session; energy, times and location stay."""
    await require_admin(call.hass, call.context)
    runtime, sid = _runtime(call), call.data[ATTR_SESSION_ID]
    if (rec := runtime.store.session(sid)) is None:
        raise _error("session_not_found")
    await runtime.async_set_session_cost(rec, _decimal(call.data["cost"]))
    return {"session": session_row(runtime, rec, call.hass.config.currency)}


ATTR_MONTHS = "months"
MONTHLY_TOTALS_SCHEMA = vol.Schema(
    _ENTRY
    | {
        vol.Optional(ATTR_VEHICLE): cv.string,
        vol.Optional(ATTR_MONTHS, default=12): vol.All(vol.Coerce(int), vol.Range(min=1, max=36)),
    }
)


async def _get_monthly_totals(call: ServiceCall) -> ServiceResponse:
    """Totals per local month and location, read from the start-family series (N2).

    Each session counts in the month of its start, as in the sensors. The series to read come
    from the Store (vehicle x location pairs of its sessions), so a location that is no longer
    configured still counts under its stored id; the values come from the recorder.
    """
    hass, runtime = call.hass, _runtime(call)
    vehicles = (
        {_vehicle_id(hass, runtime, call.data[ATTR_VEHICLE])}
        if ATTR_VEHICLE in call.data
        else set(runtime.vehicles)
    )
    pairs = {
        (rec.vehicle_id, backfill.start_location(rec))
        for rec in runtime.store.sessions
        if rec.vehicle_id in vehicles
    }
    ids = {
        backfill.start_id(vid, loc, q): (loc, i)
        for vid, loc in pairs
        for i, q in enumerate(backfill.START_QUANTITIES)
    }
    first = month_start(dt_util.utcnow())
    index = first.year * 12 + first.month - 1 - (call.data[ATTR_MONTHS] - 1)
    first = first.replace(year=index // 12, month=index % 12 + 1)
    try:  # never silent zeros: no recorder, or a failed query, is an error
        recorder = get_instance(hass)
    except KeyError as err:  # not loaded
        raise _error("recorder_unavailable") from err
    try:
        stats = (
            await recorder.async_add_executor_job(
                statistics_during_period, hass, first, None, set(ids), "month", None, {"change"}
            )
            if ids
            else {}
        )
    except (SQLAlchemyError, HomeAssistantError) as err:
        raise _error("recorder_unavailable") from err
    # month -> location -> [energy, cost, sessions]
    months: dict[str, dict[str, list[float]]] = {}
    month = first
    while month <= dt_util.now():
        months[month.strftime("%Y-%m")] = {}
        month = (month + timedelta(days=32)).replace(day=1)
    for stat, rows in stats.items():
        loc, i = ids[stat]
        for row in rows:
            key = dt_util.as_local(dt_util.utc_from_timestamp(row["start"])).strftime("%Y-%m")
            if key in months and row.get("change"):
                months[key].setdefault(loc, [0.0, 0.0, 0.0])[i] += row["change"]
    order = [*runtime.subentries(SUBENTRY_LOCATION), LOCATION_OTHER, LOCATION_UNKNOWN]

    def _rank(loc: str) -> tuple[int, str]:
        return (order.index(loc) if loc in order else len(order), loc)

    def _values(energy: float, cost: float, sessions: float) -> dict[str, Any]:
        return {
            "sessions": round(sessions),
            "energy_kwh": round(energy, 3),
            "cost": round(cost, 2),
        }

    return {
        "currency": hass.config.currency,
        "months": [
            {
                "month": key,
                **_values(*(sum(v[i] for v in locs.values()) for i in range(3))),
                "locations": [
                    {
                        "location_id": loc,
                        "location": runtime.location_name(loc),
                        **_values(*locs[loc]),
                    }
                    for loc in sorted(locs, key=_rank)
                ],
            }
            for key, locs in months.items()
        ],
    }


def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""
    hass.services.async_register(
        DOMAIN,
        "get_sessions",
        _get_sessions,
        schema=GET_SESSIONS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    for name, handler, schema, response in (
        ("get_monthly_totals", _get_monthly_totals, MONTHLY_TOTALS_SCHEMA, SupportsResponse.ONLY),
        ("add_meter_reading", _add_meter_reading, ADD_SCHEMA, SupportsResponse.OPTIONAL),
        ("edit_meter_reading", _edit_meter_reading, EDIT_SCHEMA, SupportsResponse.OPTIONAL),
        ("delete_meter_reading", _delete_meter_reading, DELETE_SCHEMA, SupportsResponse.NONE),
        ("set_session_meter", _set_session_meter, SET_SESSION_SCHEMA, SupportsResponse.OPTIONAL),
        ("export_meter_readings", _export_meter_readings, EXPORT_SCHEMA, SupportsResponse.ONLY),
        ("match_meter_readings", _match_meter_readings, MATCH_SCHEMA, SupportsResponse.OPTIONAL),
        ("add_session", _add_session, ADD_SESSION_SCHEMA, SupportsResponse.OPTIONAL),
        ("import_sessions", _import_sessions, IMPORT_SCHEMA, SupportsResponse.OPTIONAL),
        ("delete_session", _delete_session, DELETE_SESSION_SCHEMA, SupportsResponse.OPTIONAL),
        ("accept_session", _accept_session, ACCEPT_SESSION_SCHEMA, SupportsResponse.OPTIONAL),
        (
            "set_session_cost",
            _set_session_cost,
            SET_SESSION_COST_SCHEMA,
            SupportsResponse.OPTIONAL,
        ),
    ):
        hass.services.async_register(
            DOMAIN, name, handler, schema=schema, supports_response=response
        )
