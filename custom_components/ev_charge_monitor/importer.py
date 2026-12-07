"""Import of past sessions from the recorder (plan 02, slices 3-4).

Entity ids from the call are used to read the recorder and nothing else: they never reach the
engine, the Store, the response or the log. Tracker coordinates stay in memory (privacy rule).

Threads: ``read_history`` and ``replay`` run in the executor (all the CPU work). On the event
loop stay only the zone lookup (one per session) and the overlap check with the Store.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.components.zone import async_active_zone
from homeassistant.const import (
    ATTR_GPS_ACCURACY,
    ATTR_LATITUDE,
    ATTR_LONGITUDE,
    ATTR_UNIT_OF_MEASUREMENT,
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant, State

from .backfill import session_hours
from .const import DOMAIN, LOCATION_UNKNOWN, SUBENTRY_LOCATION
from .engine.detector import DetectorConfig
from .engine.history import (
    TICK,
    Period,
    Row,
    import_periods,
    unsupported_rows,
)
from .engine.models import Session, SessionFlag, avg_kw, implausible, to_utc
from .runtime import EvRuntime, VehicleRuntime
from .store import StoredSession

# Service field -> engine role. The only entities a period can map (no other sensor is read).
ROLE_FIELDS = {
    "power_entity": "power",
    "status_entity": "status",
    "plug_entity": "plug",
    "soc_entity": "soc",
}
TRACKER_FIELD = "tracker_entity"
_STATE_DOMAINS = (
    "sensor",
    "binary_sensor",
    "select",
    "input_select",
    "input_number",
    "input_boolean",
)
FIELD_DOMAINS = {
    "power_entity": ("sensor", "input_number"),
    "status_entity": _STATE_DOMAINS,
    "plug_entity": _STATE_DOMAINS,
    "soc_entity": ("sensor", "input_number"),
    TRACKER_FIELD: ("device_tracker", "person"),
}
CHUNK = timedelta(days=7)  # recorder read size (plan 02, section 2.6)
MAX_DAYS = 400  # longest import range
VOCABULARY_MAX = 20  # distinct values shown per role
VALUE_MAX = 32  # characters shown per value
_BAD = (STATE_UNAVAILABLE, STATE_UNKNOWN)


@dataclass(slots=True)
class PeriodSpec:
    """One item of ``periods``, clipped to the import window."""

    start: datetime
    end: datetime
    entities: dict[str, str]  # role -> entity id (power, status, plug, soc)
    tracker: str | None
    config: DetectorConfig
    location: str | None = None  # location id given for the period: the tracker is not read


@dataclass(slots=True, frozen=True)
class Fix:
    """One tracker row, reduced to what the location needs (no other attribute is kept)."""

    ts: datetime
    state: str
    lat: float | None
    lon: float | None
    acc: float


def period_config(base: DetectorConfig, item: dict[str, Any]) -> DetectorConfig:
    """The vehicle's detector config with the period's vocabulary and timing overrides."""
    words = DetectorConfig.create(
        charging_values=item.get("charging_values") or base.charging_values,
        plug_connected_values=item.get("plug_connected") or base.plug_connected_values,
        plug_disconnected_values=item.get("plug_disconnected") or base.plug_disconnected_values,
    )
    out = replace(
        base,
        charging_values=words.charging_values,
        plug_connected_values=words.plug_connected_values,
        plug_disconnected_values=words.plug_disconnected_values,
    )
    if (v := item.get("start_confirm_min")) is not None:
        out = replace(out, start_confirm=timedelta(minutes=v))
    if (v := item.get("end_after_min")) is not None:
        out = replace(out, end_after=timedelta(minutes=v))
    return out


def first_live_start(vehicle: VehicleRuntime) -> datetime | None:
    """Start of the first live session of the vehicle (stored or open)."""
    starts = [to_utc(r.session.start) for r in vehicle.history(live_only=True)]
    if (open_session := vehicle.detector.current_session()) is not None:
        starts.append(to_utc(open_session.start))
    return min(starts, default=None)


# ----------------------------------------------------------------------- recorder (executor)
# Recorder imports are lazy: the recorder is an after_dependency, not a requirement.
def _read(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime, *, attributes: bool
) -> Iterator[State]:
    """States of one entity in 7-day chunks, each row once, in time order.

    ``attributes`` False: state changes only, no attributes loaded. True (power: the unit;
    tracker: coordinates): attribute-only changes too. The recorder takes changes ``> start``:
    each chunk starts 1 us early so a row at exactly a boundary is kept (and deduplicated).
    """
    from homeassistant.components.recorder import history

    last: datetime | None = None
    lo = start
    while lo < end:
        hi = min(lo + CHUNK, end)
        states = history.get_significant_states(
            hass,
            lo - timedelta(microseconds=1),
            hi,
            [entity_id],
            include_start_time_state=lo == start,
            significant_changes_only=not attributes,
            no_attributes=not attributes,
        )
        for state in states.get(entity_id.lower(), []):
            if isinstance(state, State) and (last is None or state.last_updated > last):
                last = state.last_updated
                yield state
        lo = hi


def _stops(hass: HomeAssistant, start: datetime, end: datetime) -> list[datetime]:
    """``homeassistant_stop`` times in ``[start, end)`` (plan 02, section 2.4)."""
    from homeassistant.components.recorder.db_schema import Events, EventTypes
    from homeassistant.components.recorder.util import session_scope
    from homeassistant.util import dt as dt_util
    from sqlalchemy import select

    query = (
        select(Events.time_fired_ts)
        .join(EventTypes, Events.event_type_id == EventTypes.event_type_id)
        .where(EventTypes.event_type == EVENT_HOMEASSISTANT_STOP)
        .where(Events.time_fired_ts >= start.timestamp())
        .where(Events.time_fired_ts < end.timestamp())
        .order_by(Events.time_fired_ts)
    )
    with session_scope(hass=hass, read_only=True) as session:
        return [dt_util.utc_from_timestamp(ts) for (ts,) in session.execute(query)]


def oldest_state(hass: HomeAssistant) -> datetime | None:
    """Time of the oldest state row (the purge limit). Runs in the executor."""
    from homeassistant.components.recorder.db_schema import States
    from homeassistant.components.recorder.util import session_scope
    from homeassistant.util import dt as dt_util
    from sqlalchemy import func, select

    with session_scope(hass=hass, read_only=True) as session:
        ts = session.execute(select(func.min(States.last_updated_ts))).scalar()
    return None if ts is None else dt_util.utc_from_timestamp(ts)


@dataclass(slots=True)
class History:
    """What the recorder gave: engine rows and tracker fixes per period, restart stops."""

    rows: list[dict[str, list[Row]]]
    tracks: list[list[Fix]]  # one per period; empty when the period has no tracker
    stops: list[datetime]


def read_history(
    hass: HomeAssistant, specs: list[PeriodSpec], start: datetime, end: datetime
) -> History:
    """Rows of each period's mapped entities, converted chunk by chunk. Runs in the executor."""
    rows, tracks = [], []
    for spec in specs:
        by_role = {}
        for role, entity in spec.entities.items():
            power = role == "power"
            by_role[role] = [
                Row(
                    max(to_utc(s.last_updated), spec.start),  # start state -> period start
                    s.state,
                    s.attributes.get(ATTR_UNIT_OF_MEASUREMENT) if power else None,
                )
                for s in _read(hass, entity, spec.start, spec.end, attributes=power)
            ]
        rows.append(by_role)
        tracks.append(
            [
                Fix(
                    max(to_utc(s.last_updated), spec.start),
                    s.state,
                    s.attributes.get(ATTR_LATITUDE),
                    s.attributes.get(ATTR_LONGITUDE),
                    s.attributes.get(ATTR_GPS_ACCURACY, 0),
                )
                for s in _read(hass, spec.tracker, spec.start, spec.end, attributes=True)
            ]
            if spec.tracker
            else []
        )
    return History(rows, tracks, _stops(hass, start, end))


# ------------------------------------------------------------------------ replay (executor)
def tracker_fixes(track: list[Fix], sessions: list[Session], zones: set[str]) -> list[Fix | None]:
    """Per session (time order): the tracker row at its start, else the first usable row in it.

    One merge pass over rows sorted by time: cost is rows + sessions. Usable: not unavailable,
    and coordinates, or a state that is a zone slug (plan 02, 5.1).
    """
    out: list[Fix | None] = []
    i = -1  # last row at or before the session start
    for s in sessions:
        start, stop = to_utc(s.start), to_utc(s.end or s.start)
        while i + 1 < len(track) and track[i + 1].ts <= start:
            i += 1
        found = None
        j = max(i, 0)
        while j < len(track) and (j == i or track[j].ts <= stop):
            row = track[j]
            if row.state not in _BAD and (
                (row.lat is not None and row.lon is not None) or row.state in zones
            ):
                found = row
                break
            j += 1
        out.append(found)
    return out


def _vocabulary(rows: list[Row]) -> tuple[dict[str, int], bool]:
    counts = Counter(r.state[:VALUE_MAX] for r in rows)
    return dict(counts.most_common(VOCABULARY_MAX)), len(counts) > VOCABULARY_MAX


@dataclass(slots=True)
class Replay:
    """Sessions found before ``end``, their tracker fix, and the per-period summary."""

    sessions: list[Session]
    fixes: list[Fix | None]
    periods: list[dict[str, Any]]
    hours: list[dict[str, str]]  # per session: kWh per UTC hour (plan 02, 6.1)
    locations: list[str | None]  # per session: the location of its period, if given


def replay(specs: list[PeriodSpec], history: History, end: datetime, zones: set[str]) -> Replay:
    """Engine replay and summary; pure Python, runs in the executor.

    The last period runs on past ``end`` with no rows, so a session that stopped less than
    ``end_after + merge_gap`` before ``end`` still ENDS; one still charging at ``end`` stays open
    and is dropped (the live detector owns it).
    """
    periods, horizon = [], end
    for spec, rows in zip(specs, history.rows, strict=True):
        period_end = spec.end
        if spec.end == end:
            cfg = spec.config
            period_end = horizon = end + cfg.end_after + cfg.merge_gap + 2 * TICK
        periods.append(Period(spec.start, period_end, rows, spec.config, list(history.stops)))
    sessions = sorted(
        (s for s in import_periods(periods, until=horizon) if to_utc(s.start) < end),
        key=lambda s: to_utc(s.start),
    )
    summary = []
    for spec, period in zip(specs, periods, strict=True):
        status, status_cut = _vocabulary(period.rows.get("status", []))
        plug, plug_cut = _vocabulary(period.rows.get("plug", []))
        summary.append(
            {
                "from": spec.start.isoformat(),
                "to": spec.end.isoformat(),
                "location": spec.location,
                "rows": sum(len(v) for v in period.rows.values()),
                "restarts": sum(spec.start <= t < spec.end for t in history.stops),
                "skipped_rows": dict(Counter(r.unit or "" for r in unsupported_rows(period.rows))),
                "vocabulary": {"status": status, "plug": plug},
                "vocabulary_truncated": status_cut or plug_cut,
            }
        )
    # Match each session only in the period that holds its start: never a fix of another period.
    fixes: list[Fix | None] = [None] * len(sessions)
    locations: list[str | None] = [None] * len(sessions)
    for spec, track in zip(specs, history.tracks, strict=True):
        inside = [k for k, s in enumerate(sessions) if spec.start <= to_utc(s.start) < spec.end]
        for k in inside:
            locations[k] = spec.location
        for k, fix in zip(
            inside, tracker_fixes(track, [sessions[k] for k in inside], zones), strict=True
        ):
            fixes[k] = fix
    return Replay(sessions, fixes, summary, [session_hours(s) for s in sessions], locations)


# ------------------------------------------------------------------------- response (loop)
def _location(hass: HomeAssistant, runtime: EvRuntime, fix: Fix | None) -> str:
    """Location id of a tracker fix with today's zones."""
    if fix is None:
        return LOCATION_UNKNOWN
    if fix.lat is not None and fix.lon is not None:
        zone = async_active_zone(hass, fix.lat, fix.lon, fix.acc)
        return runtime.location_for_zone(zone.entity_id if zone else None)
    return runtime.location_for_zone(f"zone.{fix.state}")


def import_response(
    hass: HomeAssistant,
    runtime: EvRuntime,
    vehicle: VehicleRuntime,
    result: Replay,
    window: tuple[datetime, datetime],
    row: Any,
    *,
    dry_run: bool,
    limits: tuple[Decimal, Decimal],
) -> tuple[dict[str, Any], list[StoredSession], list[StoredSession], dict[str, str]]:
    """The response (counts, kWh, cost, skipped rows, overlaps, gaps), new and flagged records,
    and the stored sessions to move (session id -> location id).

    Cost: today's price of the location, flag ``price_today`` (Q7.8). Stores nothing.
    ``limits``: max average kW at a configured location, and at ``other`` / ``unknown``. A new
    session above it gets ``implausible``; so does a stored imported duplicate that is not yet
    flagged or confirmed (returned as the third list, flagged by the caller on a real run).
    A stored imported duplicate at ``unknown`` whose start is in a period with a location moves
    there (not a manual one); the check above then uses the limit of that location.
    """
    start, end = window
    items, new, existing, flagged, relocated = [], [], [], [], []
    moves: dict[str, str] = {}
    configured = runtime.subentries(SUBENTRY_LOCATION)
    skip = {SessionFlag.MANUAL, SessionFlag.IMPLAUSIBLE, SessionFlag.CONFIRMED}  # never checked

    def period_location(ts: datetime) -> str | None:
        """The given location of the period that holds ``ts`` (None: tracker or none)."""
        t = to_utc(ts)
        for p in result.periods:
            if datetime.fromisoformat(p["from"]) <= t < datetime.fromisoformat(p["to"]):
                return p["location"]
        return None

    def limit(s: Session) -> Decimal:
        return limits[0] if moves.get(s.session_id, s.location_id) in configured else limits[1]

    def listed(s: Session, **extra: Any) -> dict[str, Any]:
        kw = avg_kw(s)
        return {
            "session_id": s.session_id,
            "start": s.start.isoformat(),
            "energy_kwh": float(round(s.energy_kwh, 3)),
            "avg_kw": None if kw is None else float(round(kw, 1)),
            "max_kw": float(limit(s)),
            **extra,
        }

    # ponytail: the overlap check scans the Store per session (sessions x stored); index by
    # vehicle and start if imports of thousands of sessions get slow.
    for s, fix, hours, given in zip(
        result.sessions, result.fixes, result.hours, result.locations, strict=True
    ):
        s.location_id = given or _location(hass, runtime, fix)
        s.segments = []
        price = runtime.session_price(s, s.location_id)  # bi / tri: spread evenly
        s.cost = vehicle.cost(s, price)
        if s.cost is not None:
            s.flags.add(SessionFlag.PRICE_TODAY)
        rec = StoredSession(vehicle.id, s, price, hours=hours)
        dup = runtime.store.overlapping(vehicle.id, s.start, s.end or s.start)
        if dup is None:
            if implausible(s, limit(s)):
                s.flags.add(SessionFlag.IMPLAUSIBLE)
                flagged.append(listed(s, existing=False))
            new.append(rec)
        else:
            d = dup.session
            target = period_location(d.start)  # its own start, not the new session's
            if (
                target
                and target != LOCATION_UNKNOWN
                and SessionFlag.IMPORTED in d.flags
                and SessionFlag.MANUAL not in d.flags
                and d.location_id == LOCATION_UNKNOWN
                and d.session_id not in moves
            ):
                moves[d.session_id] = target
                relocated.append(
                    {
                        "session_id": d.session_id,
                        "start": d.start.isoformat(),
                        "from": d.location_id,
                        "to": target,
                    }
                )
            if (
                SessionFlag.IMPORTED in d.flags
                and not skip & d.flags
                and dup not in existing
                and implausible(d, limit(d))
            ):
                existing.append(dup)
                flagged.append(listed(d, existing=True))
            # The row shows the flag only when the stored session has it or gets it now.
            if SessionFlag.IMPLAUSIBLE in d.flags or dup in existing:
                s.flags.add(SessionFlag.IMPLAUSIBLE)
        kw = avg_kw(s)
        items.append(
            row(rec)
            | {
                "duplicate_of": dup.session.session_id if dup else None,
                "avg_kw": None if kw is None else float(round(kw, 1)),
                "max_kw": float(limit(s)),
            }
        )
    fresh = [i for i in items if i["duplicate_of"] is None]
    sessions = result.sessions
    response = {
        "dry_run": dry_run,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "sessions": items,
        "periods": result.periods,
        "totals": {
            "sessions": len(items),
            "new": len(fresh),
            "duplicates": len(items) - len(fresh),
            "energy_kwh": round(sum(i["energy_kwh"] for i in items), 3),
            "new_energy_kwh": round(sum(i["energy_kwh"] for i in fresh), 3),
            "counted_energy_kwh": round(
                sum(i["energy_kwh"] for i in fresh if SessionFlag.IMPLAUSIBLE not in i["flags"]), 3
            ),
            "implausible_new": sum(not f["existing"] for f in flagged),
            "implausible_existing": sum(f["existing"] for f in flagged),
            "relocated": len(relocated),
            "with_gaps": sum(SessionFlag.GAPS in s.flags for s in sessions),
            "gaps_min": round(sum(float(s.gaps_min) for s in sessions), 1),
            "skipped_rows": sum(sum(p["skipped_rows"].values()) for p in result.periods),
        },
        "implausible": flagged,
        "relocated": relocated,
    }
    return response, new, existing, moves


# ponytail: texts in code (en + pt), as in meter.py; move to translations if more languages come.
_TEXT = {
    "en": (
        "Sessions imported",
        "{new} session(s) imported, {kwh} kWh counted. {skipped} skipped (already stored).",
        " Implausible (not counted): {new} new, {existing} already stored.",
    ),
    "pt": (
        "Sessões importadas",
        "{new} sessão(ões) importada(s), {kwh} kWh contados. {skipped} ignorada(s) (já guardadas).",
        " Implausíveis (não contadas): {new} nova(s), {existing} já guardada(s).",
    ),
}


def notify_import(
    hass: HomeAssistant, runtime: EvRuntime, totals: dict[str, Any], locations: set[str]
) -> None:
    """One summary after a real import (Q7.7): counts and kWh only, no locations, no dates.

    To each meter notify target of the new sessions' locations (each target once); without one,
    a persistent notification.
    """
    lang = "pt" if (hass.config.language or "").startswith("pt") else "en"
    title, message, extra = _TEXT[lang]
    message = message.format(
        new=totals["new"], kwh=totals["counted_energy_kwh"], skipped=totals["duplicates"]
    )
    if totals["implausible_new"] or totals["implausible_existing"]:
        message += extra.format(
            new=totals["implausible_new"], existing=totals["implausible_existing"]
        )
    targets = {
        m.notify_target: m
        for lid, m in runtime.meters.items()
        if lid in locations and m._target_ok()
    }
    for meter in targets.values():
        meter._notify({"title": title, "message": message})
    if not targets:
        persistent_notification.async_create(
            hass, message, title, f"{DOMAIN}_import_{runtime.entry.entry_id}"
        )
