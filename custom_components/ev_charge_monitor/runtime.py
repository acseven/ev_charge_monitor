"""Runtime objects: binds the pure engine to Home Assistant states."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from homeassistant.components.zone import async_active_zone
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import (
    ATTR_GPS_ACCURACY,
    ATTR_LATITUDE,
    ATTR_LONGITUDE,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.util import dt as dt_util

from . import backfill
from .alerts import ChargeAlerts
from .backfill import session_hours
from .const import (
    CONF_ADVANCED,
    CONF_CHARGING_VALUES,
    CONF_CYCLE,
    CONF_END_AFTER_MIN,
    CONF_MERGE_GAP_MIN,
    CONF_METER_MODE,
    CONF_MIN_POWER_W,
    CONF_MIN_SESSION_KWH,
    CONF_NEW_PERIODS_FROM,
    CONF_OTHER_PRICE,
    CONF_PERIODS,
    CONF_PLUG_CONNECTED,
    CONF_PLUG_DISCONNECTED,
    CONF_PLUG_ENTITY,
    CONF_POWER_ENTITY,
    CONF_PRICE,
    CONF_PRICE_ENTITY,
    CONF_SOC_ENTITY,
    CONF_START_CONFIRM_MIN,
    CONF_STATUS_ENTITY,
    CONF_TARIFF,
    CONF_TARIFF_KIND,
    CONF_TRACKER_ENTITY,
    CONF_USABLE_CAPACITY,
    CONF_ZONE,
    DEFAULT_CHARGING_STATUS_VALUES,
    DEFAULT_END_AFTER,
    DEFAULT_MERGE_GAP,
    DEFAULT_MIN_POWER_W,
    DEFAULT_MIN_SESSION_KWH,
    DEFAULT_OTHER_PRICE,
    DEFAULT_PLUG_CONNECTED_VALUES,
    DEFAULT_PLUG_DISCONNECTED_VALUES,
    DEFAULT_START_CONFIRM,
    DEFAULT_USABLE_CAPACITY_KWH,
    DOMAIN,
    ISSUE_NEW_PERIODS,
    LOCATION_OTHER,
    LOCATION_UNKNOWN,
    METER_MANUAL,
    NEW_PERIODS_REMIND_FROM,
    PERIOD_PRICE,
    SUBENTRY_LOCATION,
    SUBENTRY_TARIFF,
    SUBENTRY_VEHICLE,
)
from .contract import KmContract
from .engine.costs import to_cents
from .engine.detector import (
    DetectorConfig,
    DetectorEvent,
    EventKind,
    Phase,
    Sample,
    SessionDetector,
)
from .engine.models import (
    CostBreakdown,
    CostLine,
    EnergySegment,
    Session,
    SessionFlag,
    counts,
    hours_between,
    to_utc,
)
from .engine.tariffs import (
    PERIODS_BY_KIND,
    Cycle,
    Tariff,
    TariffKind,
    cost_by_period,
    split_energy,
    split_to_dict,
)
from .meter import MeterLocation, priced
from .store import EvStore, StoredSession

type EvConfigEntry = ConfigEntry[EvRuntime]
type Listener = Callable[[DetectorEvent | None], None]

TICK = timedelta(seconds=60)
LOCATION_REFRESH = timedelta(seconds=30)  # location month totals during a live session
_BAD_STATES = (STATE_UNAVAILABLE, STATE_UNKNOWN)

_LOGGER = logging.getLogger(__name__)


def _dec(value: Any) -> Decimal | None:
    try:
        return None if value is None else Decimal(str(value))
    except InvalidOperation:
        return None


def period_tariff(data: Any) -> Tariff | None:
    """Engine tariff of a bi / tri tariff subentry's data; None for a simple one."""
    kind = TariffKind(data.get(CONF_TARIFF_KIND, TariffKind.SIMPLE))
    if kind is TariffKind.SIMPLE:
        return None
    periods = data.get(CONF_PERIODS) or {}
    switch = periods.get(CONF_NEW_PERIODS_FROM)
    return Tariff(
        kind,
        Cycle(periods.get(CONF_CYCLE, Cycle.DAILY)),
        prices={p: _dec(periods.get(PERIOD_PRICE.format(p.value))) for p in PERIODS_BY_KIND[kind]},
        new_periods_from=date.fromisoformat(switch) if switch else None,
    )


def month_start(now: datetime) -> datetime:
    """First instant of the local month that contains ``now``."""
    local = dt_util.as_local(now)
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


class EvRuntime:
    """``entry.runtime_data``: the Store plus one VehicleRuntime per vehicle subentry."""

    def __init__(self, hass: HomeAssistant, entry: EvConfigEntry, store: EvStore) -> None:
        self.hass = hass
        self.entry = entry
        self.store = store
        self.vehicles = {
            sid: VehicleRuntime(hass, self, sub)
            for sid, sub in entry.subentries.items()
            if sub.subentry_type == SUBENTRY_VEHICLE
        }
        self.meters = {
            sid: MeterLocation(hass, self, sub)
            for sid, sub in self.subentries(SUBENTRY_LOCATION).items()
            if sub.data.get(CONF_METER_MODE) == METER_MANUAL
        }
        self._listeners: list[Callable[[], None]] = []
        self.import_lock = asyncio.Lock()  # one import at a time (plan 02, section 2.6)
        self.savings_lock = asyncio.Lock()  # one savings write at a time: a stale one must not win

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call ``listener`` when sessions or meter readings change (location entities)."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_notify(self) -> None:
        """Tell the location entities and the vehicle entities to update."""
        for listener in list(self._listeners):
            listener()

    def subentries(self, kind: str) -> dict[str, ConfigSubentry]:
        """Subentries of one type."""
        return {k: v for k, v in self.entry.subentries.items() if v.subentry_type == kind}

    def location_name(self, location_id: str | None) -> str | None:
        """Display name of a location id (subentry title, or the id of an implicit one)."""
        sub = self.entry.subentries.get(location_id or "")
        return sub.title if sub else location_id

    def location_for_zone(self, zone_entity_id: str | None) -> str:
        """Location subentry id for a zone, or ``other``."""
        for sid, sub in self.subentries(SUBENTRY_LOCATION).items():
            if zone_entity_id is not None and sub.data.get(CONF_ZONE) == zone_entity_id:
                return sid
        return LOCATION_OTHER

    def tariff_for(self, location_id: str | None) -> ConfigSubentry | None:
        """Tariff subentry of a configured location (None for other / unknown / no tariff)."""
        location = self.entry.subentries.get(location_id or "")
        if location is None or location.subentry_type != SUBENTRY_LOCATION:
            return None
        tariff = self.entry.subentries.get(location.data.get(CONF_TARIFF, ""))
        return tariff if tariff is not None and tariff.subentry_type == SUBENTRY_TARIFF else None

    def price_for(self, location_id: str | None) -> Decimal | None:
        """€/kWh now at a location; None when unknown (no tariff, no price)."""
        if location_id == LOCATION_OTHER:
            return _dec(self.entry.options.get(CONF_OTHER_PRICE, DEFAULT_OTHER_PRICE))
        if (tariff := self.tariff_for(location_id)) is None:
            return None
        if (plan := period_tariff(tariff.data)) is not None:
            return plan.price_at(dt_util.utcnow())  # the ERSE period in force now
        if entity_id := tariff.data.get(CONF_PRICE_ENTITY):
            state = self.hass.states.get(entity_id)
            return None if state is None else _dec(state.state)
        return _dec(tariff.data.get(CONF_PRICE))

    def session_price(self, session: Session, location_id: str | None) -> Decimal | None:
        """€/kWh for a session at a location; None when unknown.

        Bi / tri tariff: the session energy split by ERSE period (``tariff_split``), and the
        average price of that split. A session without a timeline (import, manual, relocate,
        discarded) is spread evenly from start to end. Else: ``price_for`` (no split).
        """
        tariff = self.tariff_for(location_id)
        if tariff is None or (plan := period_tariff(tariff.data)) is None:
            session.tariff_split = {}
            return self.price_for(location_id)
        # ponytail: the live cost splits all the segments at each read; keep a running split
        # in the detector if long sessions get slow.
        split = split_energy(session.segments, plan)
        if not (kwh := sum(split.values(), Decimal(0))):
            end = session.end or dt_util.utcnow()
            hours = hours_between(session.start, end)
            if hours:
                split = split_energy(
                    [EnergySegment(session.start, end, session.energy_kwh / hours)], plan
                )
            else:
                split = {plan.period_at(session.start): session.energy_kwh}
            last = next(reversed(split), None)  # Decimal division: the rest goes to the last
            if last is not None:
                split[last] += session.energy_kwh - sum(split.values(), Decimal(0))
            kwh = session.energy_kwh
        session.tariff_split = split_to_dict(split)
        if not kwh:
            return plan.price_at(session.start)
        return sum(cost_by_period(split, plan).values(), Decimal(0)) / kwh

    @callback
    def async_check_new_periods(self) -> None:
        """Repair issue per bi / tri tariff without the new ERSE periods date, from July 2027."""
        due = dt_util.now().date() >= NEW_PERIODS_REMIND_FROM
        keep = set()
        for sid, sub in self.subentries(SUBENTRY_TARIFF).items():
            plan = period_tariff(sub.data)
            if not due or plan is None or plan.new_periods_from is not None:
                continue
            keep.add(issue := f"{ISSUE_NEW_PERIODS}_{sid}")
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_NEW_PERIODS,
                translation_placeholders={"tariff": sub.title},
                config_entry_id=self.entry.entry_id,
            )
        for domain, issue_id in list(ir.async_get(self.hass).issues):
            if domain == DOMAIN and issue_id.startswith(ISSUE_NEW_PERIODS) and issue_id not in keep:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    def relocate(self, rec: StoredSession, location_id: str) -> None:
        """Move a stored session; it is priced with today's price there (``price_today``).

        Its old start-family series are cleared here: the next ``backfill.async_write``
        (each caller makes one) rebuilds them without it.
        """
        old = backfill.start_location(rec)
        backfill.async_clear(
            self.hass,
            [backfill.start_id(rec.vehicle_id, old, q) for q in backfill.START_QUANTITIES],
        )
        s = rec.session
        s.location_id = location_id
        if SessionFlag.COST_CORRECTED in s.flags:
            return  # typed cost stays, with the price and the split it was stored with
        rec.price_per_kwh = self.session_price(s, location_id)
        s.cost = priced(s, rec.price_per_kwh)
        if s.cost is not None:
            s.flags.add(SessionFlag.PRICE_TODAY)

    async def async_set_session_cost(self, rec: StoredSession, cost: Decimal) -> None:
        """Overwrite the cost of a stored session (no original kept); totals follow.

        Saved before it returns; on a failed save the old cost comes back. The cost series are
        rebuilt from the Store, as the totals and the savings.
        """
        s = rec.session
        old = s.cost, SessionFlag.COST_CORRECTED in s.flags
        s.cost = CostBreakdown(lines=(CostLine("manual", "Corrected cost", to_cents(cost)),))
        s.flags.add(SessionFlag.COST_CORRECTED)
        try:
            await self.store.async_save()
        except BaseException:  # not saved (cancel included): as it was
            s.cost = old[0]
            if not old[1]:
                s.flags.discard(SessionFlag.COST_CORRECTED)
            backfill.async_write(self)  # a write during the save saw the new cost
            self.async_notify()
            raise
        backfill.async_write(self)
        self.async_notify()

    def live_at(self, location_id: str) -> list[Session]:
        """Sessions in progress at a location, by the same rule as the vehicle totals.

        A session counts once it is above the minimum session energy, so a discarded one never
        makes a location total go down. An ended session is in the Store, not here.
        """
        out = []
        for vehicle in self.vehicles.values():
            live = vehicle.live()
            if (
                live is not None
                and live.location_id == location_id
                and live.energy_kwh >= vehicle.detector.config.min_session_kwh
            ):
                out.append(live)
        return out


class VehicleRuntime:
    """One vehicle: its detector, live session and listeners (entities)."""

    def __init__(self, hass: HomeAssistant, runtime: EvRuntime, sub: ConfigSubentry) -> None:
        self.hass = hass
        self.runtime = runtime
        self.id = sub.subentry_id
        self.name = sub.title
        self.data = sub.data
        adv = sub.data.get(CONF_ADVANCED, {})
        config = DetectorConfig.create(
            charging_values=sub.data.get(CONF_CHARGING_VALUES) or DEFAULT_CHARGING_STATUS_VALUES,
            plug_connected_values=sub.data.get(CONF_PLUG_CONNECTED)
            or DEFAULT_PLUG_CONNECTED_VALUES,
            plug_disconnected_values=sub.data.get(CONF_PLUG_DISCONNECTED)
            or DEFAULT_PLUG_DISCONNECTED_VALUES,
            min_power_w=_dec(adv.get(CONF_MIN_POWER_W)) or DEFAULT_MIN_POWER_W,
            start_confirm=timedelta(minutes=adv[CONF_START_CONFIRM_MIN])
            if CONF_START_CONFIRM_MIN in adv
            else DEFAULT_START_CONFIRM,
            end_after=timedelta(minutes=adv[CONF_END_AFTER_MIN])
            if CONF_END_AFTER_MIN in adv
            else DEFAULT_END_AFTER,
            merge_gap=timedelta(minutes=adv[CONF_MERGE_GAP_MIN])
            if CONF_MERGE_GAP_MIN in adv
            else DEFAULT_MERGE_GAP,
            min_session_kwh=_dec(adv.get(CONF_MIN_SESSION_KWH)) or DEFAULT_MIN_SESSION_KWH,
            usable_capacity_kwh=_dec(sub.data.get(CONF_USABLE_CAPACITY))
            or DEFAULT_USABLE_CAPACITY_KWH,
        )
        saved = runtime.store.detectors.get(self.id)
        self.detector = (
            SessionDetector.from_dict(saved, config) if saved else SessionDetector(config)
        )
        self.location_id: str | None = saved.get("location_id") if saved else None
        # Last confirmed session that was discarded; shown until the next STARTED so the
        # session sensors' last_reset never moves back (recorder would double count).
        discarded = saved.get("discarded") if saved else None
        self._discarded: Session | None = Session.from_dict(discarded) if discarded else None
        self.alerts = ChargeAlerts(
            hass, self.id, self.name, sub.data, saved.get("alerts") if saved else None
        )
        self._location_refreshed: datetime | None = None
        self._listeners: list[Listener] = []
        self.contract = KmContract.create(self)

    # ------------------------------------------------------------------ wiring
    @callback
    def async_add_listener(self, listener: Listener) -> CALLBACK_TYPE:
        """Call ``listener`` after each processed sample or tick (event or None)."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Start tracking the car entities; returns the stop callback."""
        roles = {
            CONF_POWER_ENTITY: "power",
            CONF_STATUS_ENTITY: "status",
            CONF_PLUG_ENTITY: "plug",
            CONF_SOC_ENTITY: "soc",
        }
        self._roles = {self.data[k]: v for k, v in roles.items() if self.data.get(k)}
        unsubs = [
            async_track_state_change_event(self.hass, list(self._roles), self._on_state),
            async_track_time_interval(self.hass, self._on_tick, TICK),
        ]
        now = dt_util.utcnow()
        self._process(self.detector.update(self._sample(now, list(self._roles))))

        @callback
        def stop() -> None:
            for unsub in unsubs:
                unsub()

        return stop

    def _raw(self, entity_id: str) -> tuple[str, str | None]:
        state = self.hass.states.get(entity_id)
        if state is None:
            return STATE_UNAVAILABLE, None
        return state.state, state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)

    def _sample(self, now: datetime, entity_ids: list[str]) -> Sample:
        fields: dict[str, Any] = {}
        for eid in entity_ids:
            role = self._roles[eid]
            value, unit = self._raw(eid)
            fields[role] = value
            if role == "power":
                fields["power_unit"] = unit or "W"
        return Sample(ts=now, **fields)

    @callback
    def _on_state(self, event: Event[EventStateChangedData]) -> None:
        now = event.data["new_state"].last_updated if event.data["new_state"] else dt_util.utcnow()
        self._process(self.detector.update(self._sample(now, [event.data["entity_id"]])))

    @callback
    def _on_tick(self, now: datetime) -> None:
        self._process(self.detector.tick(now))

    # ------------------------------------------------------------------ sessions
    def _process(self, events: list[DetectorEvent]) -> None:
        resolved_late = self.location_id == LOCATION_UNKNOWN and self._retry_location()
        ended: list[StoredSession] = []
        for event in events:
            if event.kind is EventKind.STARTED:
                self.location_id = self._resolve_location()
                self._discarded = None
                if meter := self.runtime.meters.get(self.location_id):
                    meter.on_started(event.session)
            elif event.kind is EventKind.ENDED:
                rec = self._finish(event.session)
                ended.append(rec)
                if meter := self.runtime.meters.get(rec.session.location_id or ""):
                    meter.on_ended(rec)
                else:
                    self.runtime.async_notify()
            elif event.kind is EventKind.DISCARDED and event.session is not None:
                if meter := self.runtime.meters.get(self.location_id or ""):
                    meter.on_discarded(event.session.session_id)
                self._keep_discarded(event.session)
        self.alerts.update(self.detector, events, self.location_id, dt_util.utcnow())
        store = self.runtime.store
        store.detectors[self.id] = self.detector.to_dict() | {
            "location_id": self.location_id,
            "discarded": None if self._discarded is None else self._discarded.to_dict(),
            "alerts": self.alerts.to_dict(),
        }
        if resolved_late or any(e.kind in (EventKind.STARTED, EventKind.ENDED) for e in events):
            # B1: no debounce at start / end / late resolve (R11: the meter-start push is out),
            # so an unclean stop does not lose the session or send the push twice.
            self.hass.async_create_task(self._async_save(ended), eager_start=True)
        else:
            store.schedule_save()
        for event in events or [None]:
            for listener in list(self._listeners):
                listener(event)
        if self.live() is not None:
            # Location month totals follow the charge, at most every LOCATION_REFRESH: each
            # meter sensor scans its rows. The end of the session notifies at once (ENDED).
            now, last = dt_util.utcnow(), self._location_refreshed
            if last is None or now - last >= LOCATION_REFRESH:
                self._location_refreshed = now
                self.runtime.async_notify()

    async def _async_save(self, ended: list[StoredSession]) -> None:
        """Save now; then the statistics rows of the ended sessions (never before the save)."""
        try:
            await self.runtime.store.async_save()
        except OSError:
            _LOGGER.exception("Store save failed; statistics not written")
            return
        if ended:  # rows from the first ended hour on; the sums come from the Store
            hours = [datetime.fromisoformat(h) for rec in ended for h in rec.hours or ()]
            backfill.async_write(self.runtime, since=min(hours, default=None))

    def _retry_location(self) -> bool:
        """B1: the tracker had no usable state at the start; try again while the session is open.

        True when the location is resolved now.
        """
        if (location := self._resolve_location()) == LOCATION_UNKNOWN:
            return False
        self.location_id = location
        if (meter := self.runtime.meters.get(location)) and (
            session := self.detector.current_session()
        ):
            meter.on_started(session)
        return True

    def _resolve_location(self) -> str:
        tracker = self.data.get(CONF_TRACKER_ENTITY)
        state = self.hass.states.get(tracker) if tracker else None
        if state is None or state.state in _BAD_STATES:
            return LOCATION_UNKNOWN
        lat, lon = state.attributes.get(ATTR_LATITUDE), state.attributes.get(ATTR_LONGITUDE)
        if lat is None or lon is None:
            return LOCATION_UNKNOWN
        # Coordinates stay in memory: never stored or logged (privacy rule).
        zone = async_active_zone(self.hass, lat, lon, state.attributes.get(ATTR_GPS_ACCURACY, 0))
        return self.runtime.location_for_zone(zone.entity_id if zone else None)

    def _keep_discarded(self, session: Session) -> None:
        if self.location_id is None:
            return  # pending blip: never shown, nothing to keep
        session.location_id = self.location_id
        session.segments = []
        session.cost = self.cost(session, self.runtime.session_price(session, self.location_id))
        self._discarded = session
        self.location_id = None

    def _finish(self, session: Session) -> StoredSession:
        session.location_id = self.location_id
        hours = session_hours(session)  # from the segments, before they are dropped
        price = self.runtime.session_price(session, self.location_id)  # split by segments too
        session.segments = []
        session.cost = self.cost(session, price)
        tariff = self.runtime.tariff_for(self.location_id)
        if tariff is not None and tariff.data.get(CONF_PRICE_ENTITY):
            # Decision 3: price entity read once, at session end (per segment in v0.2).
            session.flags.add(SessionFlag.PRICE_AT_END)
        rec = StoredSession(self.id, session, price, hours=hours)
        self.runtime.store.add_session(rec)
        self.location_id = None
        return rec

    @staticmethod
    def cost(session: Session, price: Decimal | None) -> Any:
        """Cost breakdown of a session at ``price`` €/kWh (None without a price)."""
        return priced(session, price)

    # ------------------------------------------------------------------ views for entities
    def history(self, live_only: bool = True) -> list[StoredSession]:
        """Finished sessions of this vehicle; entities see live ones only (plan 02, section 6)."""
        return self.runtime.store.query(vehicle_id=self.id, live_only=live_only)

    def live(self) -> Session | None:
        """Confirmed session in progress, with location and live cost (never PENDING)."""
        if self.detector.phase is Phase.PENDING:
            return None
        session = self.detector.current_session()
        if session is not None:
            session.location_id = self.location_id
            session.cost = self.cost(session, self.runtime.session_price(session, self.location_id))
        return session

    def shown(self) -> Session | None:
        """Live session, else the last discarded one (until next start), else the last finished."""
        if (live := self.live()) is not None:
            return live
        if self._discarded is not None:
            return self._discarded
        history = self.history()
        return history[-1].session if history else None

    def totals(self, since: datetime | None = None) -> tuple[Decimal, Decimal]:
        """(kWh, cost) of finished sessions started at or after ``since``, plus the live one.

        Finished: live, imported and manual, as the location sensors; an implausible one does
        not count. The live session counts only once it is above the minimum session energy,
        so a discarded session never makes a total go down.
        """
        sessions = [r.session for r in self.history(live_only=False) if counts(r.session)]
        live = self.live()
        if live is not None and live.energy_kwh >= self.detector.config.min_session_kwh:
            sessions.append(live)
        if since is not None:
            sessions = [s for s in sessions if to_utc(s.start) >= to_utc(since)]
        kwh = sum((s.energy_kwh for s in sessions), Decimal(0))
        cost = sum((s.cost.total for s in sessions if s.cost), Decimal(0))
        return kwh, cost
