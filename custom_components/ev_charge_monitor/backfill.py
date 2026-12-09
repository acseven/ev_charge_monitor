"""External statistics (plan 02, section 6.1): kWh and cost per UTC hour per vehicle and location.

Two series (energy, cost) per vehicle subentry and per configured location (``other`` /
``unknown``: none), built from the Store. The same hours are also imported into the long-term
statistics of the vehicle's total and month sensors (R29), so their own history reaches back to
the first session. That import is an upsert by (entity, hour): a second run gives the same rows.

A second family (plan v0.3, 3.1, N2): energy, cost and sessions per vehicle x location pair
(``other`` and ``unknown`` too), one row per session at the hour of its start. Summed over a
local month, it gives the month totals of the sensors: each session in its start month.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    async_import_statistics,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LOCATION_OTHER, LOCATION_UNKNOWN, SUBENTRY_LOCATION, SUBENTRY_VEHICLE
from .engine.history import split_hours, spread_hours
from .engine.models import Session, counts

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .runtime import EvRuntime
    from .store import StoredSession

KWH = Decimal("0.001")
_KINDS = {SUBENTRY_VEHICLE: "vehicle", SUBENTRY_LOCATION: "location"}
ENERGY, COST, SAVINGS, SESSIONS = "energy", "cost", "savings", "sessions"
START_QUANTITIES = (ENERGY, COST, SESSIONS)
# vehicle sensor keys (total, month) that follow each series
SENSOR_KEYS = {ENERGY: ("total_energy", "month_energy"), COST: ("total_cost", "month_cost")}


def session_hours(session: Session) -> dict[str, str]:
    """kWh per UTC hour, 3 decimals, each >= 0; the hours add up to the rounded energy.

    Rounded running sums: hour i = q(cum_i) - q(cum_i-1), the last cum is the session energy.
    From the integrator segments; without segments, the energy spread evenly over the session.
    """
    energy = session.energy_kwh
    split = split_hours(session.segments) or spread_hours(
        session.start, session.end or session.start, energy
    )
    hours, cum, done = {}, Decimal(0), Decimal(0)
    for k, (h, kwh) in enumerate(split.items()):
        cum = energy if k == len(split) - 1 else min(cum + kwh, energy)
        hours[h.isoformat()] = str(cum.quantize(KWH) - done)
        done = cum.quantize(KWH)
    return hours


def session_cost_hours(session: Session, hours: dict[str, str]) -> dict[str, Decimal]:
    """The session cost spread over its hours as its energy: cost per kWh x that hour's kWh.

    The last hour takes the remainder, so the hours add up to the cost exactly. No cost: 0.
    No energy at all: the whole cost in the first hour.
    """
    total = session.cost.total if session.cost else Decimal(0)
    kwh = [(h, Decimal(v)) for h, v in hours.items()]
    energy = sum((v for _, v in kwh), Decimal(0))
    out, done = {}, Decimal(0)
    for k, (h, v) in enumerate(kwh):
        share = total * v / energy if energy else total * (k == 0)
        out[h] = total - done if k == len(kwh) - 1 else share
        done += out[h]
    return out


def statistic_id(kind: str, subentry_id: str, quantity: str = ENERGY) -> str:
    """Generic id: subentry id only, never a name (ULIDs are lowered for the recorder)."""
    return f"{DOMAIN}:{_KINDS[kind]}_{subentry_id.lower()}_{quantity}"


def start_id(vehicle_id: str, location_id: str, quantity: str) -> str:
    """Id of a series of the start family (N2): subentry ids (or other / unknown) only."""
    return f"{DOMAIN}:start_{vehicle_id.lower()}_{location_id.lower()}_{quantity}"


def start_location(rec: StoredSession) -> str:
    """The location of a session in the start family (no location stored: ``unknown``)."""
    return rec.session.location_id or LOCATION_UNKNOWN


def start_hour(start: datetime) -> datetime:
    """UTC hour of a session's start row; never in the local month before the start.

    In a zone with a half-hour offset, the start rounded down to the hour can fall in the last
    half hour of the previous local month: the row then goes to the next hour.
    """
    from .runtime import month_start  # import cycle: runtime imports this module

    start = dt_util.as_utc(start)
    hour = start.replace(minute=0, second=0, microsecond=0)
    return hour if month_start(hour) == month_start(start) else hour + timedelta(hours=1)


def statistic_ids(entry: ConfigEntry) -> list[str]:
    """All series ids of an entry (a vehicle's savings series too, if it has none yet).

    Start family: each vehicle x (each location, other, unknown) pair.
    """
    vehicles = [
        sid for sid, sub in entry.subentries.items() if sub.subentry_type == SUBENTRY_VEHICLE
    ]
    locations = [
        sid for sid, sub in entry.subentries.items() if sub.subentry_type == SUBENTRY_LOCATION
    ] + [LOCATION_OTHER, LOCATION_UNKNOWN]
    return [
        statistic_id(sub.subentry_type, sid, q)
        for sid, sub in entry.subentries.items()
        if sub.subentry_type in _KINDS
        for q in (ENERGY, COST, SAVINGS)
        if q != SAVINGS or sub.subentry_type == SUBENTRY_VEHICLE
    ] + [start_id(v, loc, q) for v in vehicles for loc in locations for q in START_QUANTITIES]


def session_series(entry: ConfigEntry, rec: StoredSession) -> list[str]:
    """Series ids that hold this session: energy and cost of its vehicle and its location,
    and the three series of its vehicle x location pair (start family)."""
    subs = entry.subentries
    return [
        statistic_id(subs[sid].subentry_type, sid, q)
        for sid in (rec.vehicle_id, rec.session.location_id)
        if sid in subs and subs[sid].subentry_type in _KINDS
        for q in (ENERGY, COST)
    ] + [start_id(rec.vehicle_id, start_location(rec), q) for q in START_QUANTITIES]


def async_write(runtime: EvRuntime, since: datetime | None = None) -> None:
    """Write every series from the Store; with ``since``, only the rows from that hour on.

    The sums are always the running totals of all stored hours, so a full write is idempotent
    and a partial one (live ENDED) continues the series with no jump.
    """
    series: dict[tuple[str, str], dict[datetime, Decimal]] = defaultdict(
        lambda: defaultdict(Decimal)
    )
    subs = {
        sid: sub for sid, sub in runtime.entry.subentries.items() if sub.subentry_type in _KINDS
    }
    for rec in runtime.store.sessions:
        if not counts(rec.session):
            continue  # implausible: out of the statistics until accepted
        hours = stored_hours(rec)
        cost = session_cost_hours(rec.session, hours)
        for hour, kwh in hours.items():
            for sid in (rec.vehicle_id, rec.session.location_id):
                if sid in subs:
                    series[sid, ENERGY][datetime.fromisoformat(hour)] += Decimal(kwh)
                    series[sid, COST][datetime.fromisoformat(hour)] += cost[hour]
    for (sid, quantity), hours in series.items():
        sub = subs[sid]
        rows, total = [], Decimal(0)
        for hour in sorted(hours):
            total += hours[hour]
            if since is None or hour >= since:
                rows.append(StatisticData(start=hour, state=float(hours[hour]), sum=float(total)))
        energy = quantity == ENERGY
        metadata = StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=sub.title if energy else f"{sub.title} cost",
            source=DOMAIN,
            statistic_id=statistic_id(sub.subentry_type, sid, quantity),
            unit_class="energy" if energy else None,
            unit_of_measurement=(
                UnitOfEnergy.KILO_WATT_HOUR if energy else runtime.hass.config.currency
            ),
        )
        if rows:
            _add(runtime, metadata, rows)
    _write_start(runtime)
    _import_sensors(runtime, series, since)
    from . import savings  # import cycle: savings reads this module's cost hours

    runtime.entry.async_create_background_task(
        runtime.hass, savings.async_write(runtime), f"{DOMAIN}_savings_{runtime.entry.entry_id}"
    )


def _add(runtime: EvRuntime, metadata: StatisticMetaData, rows: list[StatisticData]) -> None:
    async_add_external_statistics(runtime.hass, metadata, rows)
    if metadata["statistic_id"] not in runtime.store.statistics:
        runtime.store.statistics.add(metadata["statistic_id"])
        runtime.store.schedule_save()


def _write_start(runtime: EvRuntime) -> None:
    """Write the start family from the Store: one row per session, at its start hour.

    ponytail: always every row (one per session, an upsert), so a live end needs no ``since``.
    A session that leaves a series (delete, implausible, relocate) has its ids cleared first.
    """
    pairs: dict[tuple[str, str], dict[datetime, list[Decimal]]] = defaultdict(
        lambda: defaultdict(lambda: [Decimal(0), Decimal(0), Decimal(0)])
    )
    for rec in runtime.store.sessions:
        if rec.vehicle_id not in runtime.vehicles or not counts(rec.session):
            continue  # a removed vehicle has no series; implausible: out until accepted
        s = rec.session
        row = pairs[rec.vehicle_id, start_location(rec)][start_hour(s.start)]
        row[0] += s.energy_kwh.quantize(KWH)
        row[1] += s.cost.total if s.cost else Decimal(0)
        row[2] += 1
    currency = runtime.hass.config.currency
    for (vid, loc), hours in pairs.items():
        title = f"{runtime.vehicles[vid].name} {runtime.location_name(loc)}"
        for i, quantity in enumerate(START_QUANTITIES):
            rows, total = [], Decimal(0)
            for hour in sorted(hours):
                total += hours[hour][i]
                rows.append(
                    StatisticData(start=hour, state=float(hours[hour][i]), sum=float(total))
                )
            _add(
                runtime,
                StatisticMetaData(
                    mean_type=StatisticMeanType.NONE,
                    has_sum=True,
                    name=f"{title} {quantity} (by start)",
                    source=DOMAIN,
                    statistic_id=start_id(vid, loc, quantity),
                    unit_class="energy" if quantity == ENERGY else None,
                    unit_of_measurement={
                        ENERGY: UnitOfEnergy.KILO_WATT_HOUR,
                        COST: currency,
                        SESSIONS: None,
                    }[quantity],
                ),
                rows,
            )


def _import_sensors(
    runtime: EvRuntime,
    series: dict[tuple[str, str], dict[datetime, Decimal]],
    since: datetime | None,
) -> None:
    """Import the vehicle series into the long-term statistics of its total and month sensors.

    One row per complete UTC hour from the first session: total sensor state = sum = running
    total; month sensor state = month to date (last_reset = the local month start), sum = the
    same running total. Rows run to the last complete hour, so the recorder's own rows (written
    before this import, with other sums) are replaced and the live ones continue from ours.
    """
    from .runtime import month_start  # import cycle: runtime imports this module

    registry = er.async_get(runtime.hass)
    end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
    for vid in runtime.vehicles:
        for quantity, keys in SENSOR_KEYS.items():
            hours = series.get((vid, quantity))
            if not hours:
                continue
            energy = quantity == ENERGY
            rows: dict[bool, list[StatisticData]] = {False: [], True: []}
            total = month = Decimal(0)
            reset = None
            hour = min(hours)
            while hour < end:
                total += hours.get(hour, Decimal(0))
                if (start := month_start(hour)) != reset:
                    reset, month = start, Decimal(0)
                month += hours.get(hour, Decimal(0))
                if since is None or hour >= since:
                    for monthly in (False, True):
                        rows[monthly].append(
                            StatisticData(
                                start=hour,
                                state=float(round(month if monthly else total, 2)),
                                sum=float(total),
                                last_reset=reset if monthly else None,
                            )
                        )
                hour += timedelta(hours=1)
            for monthly, key in zip((False, True), keys, strict=True):
                entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{vid}_{key}")
                if entity_id is None or not rows[monthly]:
                    continue
                async_import_statistics(
                    runtime.hass,
                    StatisticMetaData(
                        mean_type=StatisticMeanType.NONE,
                        has_sum=True,
                        name=None,
                        source="recorder",
                        statistic_id=entity_id,
                        unit_class="energy" if energy else None,
                        unit_of_measurement=(
                            UnitOfEnergy.KILO_WATT_HOUR if energy else runtime.hass.config.currency
                        ),
                    ),
                    rows[monthly],
                )


def async_clear(hass: HomeAssistant, ids: list[str]) -> None:
    """Drop these series (entry or subentry removed)."""
    if ids:
        get_instance(hass).async_clear_statistics(ids)


def stored_hours(rec: StoredSession) -> dict[str, str]:
    """The session's stored kWh per hour; an old live session has none: from its segments."""
    return rec.hours if rec.hours is not None else session_hours(rec.session)
