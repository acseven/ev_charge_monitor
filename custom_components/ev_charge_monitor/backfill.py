"""External statistics (plan 02, section 6.1): kWh and cost per UTC hour per vehicle and location.

Two series (energy, cost) per vehicle subentry and per configured location (``other`` /
``unknown``: none), built from the Store. The live sensors' statistics are never written.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant

from .const import DOMAIN, SUBENTRY_LOCATION, SUBENTRY_VEHICLE
from .engine.history import split_hours, spread_hours
from .engine.models import Session, counts

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .runtime import EvRuntime
    from .store import StoredSession

KWH = Decimal("0.001")
_KINDS = {SUBENTRY_VEHICLE: "vehicle", SUBENTRY_LOCATION: "location"}
ENERGY, COST, SAVINGS = "energy", "cost", "savings"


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


def statistic_ids(entry: ConfigEntry) -> list[str]:
    """All series ids of an entry (a vehicle's savings series too, if it has none yet)."""
    return [
        statistic_id(sub.subentry_type, sid, q)
        for sid, sub in entry.subentries.items()
        if sub.subentry_type in _KINDS
        for q in (ENERGY, COST, SAVINGS)
        if q != SAVINGS or sub.subentry_type == SUBENTRY_VEHICLE
    ]


def session_series(entry: ConfigEntry, rec: StoredSession) -> list[str]:
    """Series ids that hold this session: energy and cost of its vehicle and its location."""
    subs = entry.subentries
    return [
        statistic_id(subs[sid].subentry_type, sid, q)
        for sid in (rec.vehicle_id, rec.session.location_id)
        if sid in subs and subs[sid].subentry_type in _KINDS
        for q in (ENERGY, COST)
    ]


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
            async_add_external_statistics(runtime.hass, metadata, rows)
            if metadata["statistic_id"] not in runtime.store.statistics:
                runtime.store.statistics.add(metadata["statistic_id"])
                runtime.store.schedule_save()
    from . import savings  # import cycle: savings reads this module's cost hours

    runtime.entry.async_create_background_task(
        runtime.hass, savings.async_write(runtime), f"{DOMAIN}_savings_{runtime.entry.entry_id}"
    )


def async_clear(hass: HomeAssistant, ids: list[str]) -> None:
    """Drop these series (entry or subentry removed)."""
    if ids:
        get_instance(hass).async_clear_statistics(ids)


def stored_hours(rec: StoredSession) -> dict[str, str]:
    """The session's stored kWh per hour; an old live session has none: from its segments."""
    return rec.hours if rec.hours is not None else session_hours(rec.session)
