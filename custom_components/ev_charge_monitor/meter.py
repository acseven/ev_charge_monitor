"""Meter locations (plan 01, section 5): readings, cross-check, notifications and Repairs."""

from __future__ import annotations

import dataclasses
import logging
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from . import backfill
from .access import event_from_admin
from .const import (
    CONF_CHECK_ABS_KWH,
    CONF_CHECK_BELOW_PCT,
    CONF_CHECK_PCT,
    CONF_METER,
    CONF_METER_DECIMALS,
    CONF_METER_INITIAL,
    CONF_NOTIFY_TARGET,
    CONF_REMIND_AFTER_H,
    CONF_REPAIRS,
    DEFAULT_CHECK_BELOW_PCT,
    DEFAULT_CHECK_PCT,
    DEFAULT_METER_DECIMALS,
    DEFAULT_REMIND_AFTER_H,
    DOMAIN,
    LOCATION_UNKNOWN,
    SUBENTRY_LOCATION,
)
from .engine.costs import session_cost
from .engine.meter import (
    CheckResult,
    ExportRow,
    MeterError,
    MeterMark,
    MeterReading,
    ReadingKind,
    Thresholds,
    clean_kwh,
    cross_check,
    last_reading,
    quantize,
    step,
    suggest_end,
    suggest_start,
    validate,
)
from .engine.models import Session, SessionFlag, hours_between, session_source, to_utc
from .store import StoredSession

if TYPE_CHECKING:
    from .runtime import EvRuntime

_LOGGER = logging.getLogger(__name__)

EVENT_ACTION = "mobile_app_notification_action"
ACTION_PREFIX = "EVCM_"
TO_COMPLETE = "to_complete"
ISSUE_PREFIX = "meter_divergent_"
TAG_MAX_AGE = timedelta(days=30)
_NUMBER = re.compile(r"[0-9]+(?:[.,][0-9]+)?")

# ponytail: notification texts in code (en + pt); move to translations if more languages come.
_TEXT = {
    "en": {
        "start": ("Start reading?", "{location}: meter reading at the start of charging."),
        "end": ("End reading?", "{location}: meter reading at the end ({car} kWh by the car)."),
        "remind": ("End reading missing", "{location}: the end reading is still missing."),
        "check": (
            "Meter and car do not agree",
            "{location}: meter {meter} kWh, car {car} kWh ({diff} %).",
        ),
        "to_complete": ("Meter readings to complete", "{location}: {count} session(s)."),
        "use": "Use {value}",
        "enter": "Enter value",
        "fix": "Fix reading",
        "accept": "Accept",
        "refused": ("Reading not saved", "{location}: {reason}"),
        "reasons": {
            "not_a_number": "type digits only, for example 4812,6.",
            "invalid_value": "the value is out of range.",
            "reading_below_previous": "it is below the previous reading.",
            "reading_above_next": "it is above the next reading.",
            "negative_session_energy": "the end reading is below the start reading.",
            "": "the value was refused.",
        },
    },
    "pt": {
        "start": ("Leitura inicial?", "{location}: leitura do contador no início do carregamento."),
        "end": ("Leitura final?", "{location}: leitura do contador no fim ({car} kWh pelo carro)."),
        "remind": ("Falta a leitura final", "{location}: ainda falta a leitura final."),
        "check": (
            "Contador e carro não coincidem",
            "{location}: contador {meter} kWh, carro {car} kWh ({diff} %).",
        ),
        "to_complete": ("Leituras por completar", "{location}: {count} sessão(ões)."),
        "use": "Usar {value}",
        "enter": "Introduzir valor",
        "fix": "Corrigir leitura",
        "accept": "Aceitar",
        "refused": ("Leitura não guardada", "{location}: {reason}"),
        "reasons": {
            "not_a_number": "escreva só algarismos, por exemplo 4812,6.",
            "invalid_value": "o valor está fora dos limites.",
            "reading_below_previous": "é inferior à leitura anterior.",
            "reading_above_next": "é superior à leitura seguinte.",
            "negative_session_energy": "a leitura final é inferior à leitura inicial.",
            "": "o valor foi recusado.",
        },
    },
}


def priced(
    session: Session, price: Decimal | None, energy_kwh: Decimal | None = None
) -> Any:
    """Cost at ``price`` €/kWh for ``energy_kwh`` (default: car kWh); None without a price.

    Meter locations pass the meter kWh once both readings exist (Q11).
    """
    if price is None:
        return None
    kwh = session.energy_kwh if energy_kwh is None else energy_kwh
    end = session.end or dt_util.utcnow()
    return session_cost(
        [],
        energy_kwh=kwh,
        duration_min=hours_between(session.start, end) * 60,
        tariff_energy_cost=kwh * price,
    )


def check_dict(result: CheckResult | None) -> dict[str, Any] | None:
    """Cross-check result for an action response."""
    if result is None:
        return None
    pct = result.diff_pct
    return {
        "status": result.status.value,
        "diff_kwh": float(round(result.diff_kwh, 3)),
        "diff_pct": None if pct is None else float(round(pct, 1)),
    }


def _quiet(rec: StoredSession) -> bool:
    """Imported and manual sessions: no meter push and no Repairs issue (plan 02, section 7)."""
    return bool({SessionFlag.IMPORTED, SessionFlag.MANUAL} & rec.session.flags)


def parse_kwh(text: str | None) -> Decimal | None:
    """A typed meter value: digits with an optional "," or "." decimal part; None otherwise."""
    text = (text or "").strip()
    return Decimal(text.replace(",", ".")) if _NUMBER.fullmatch(text) else None


Pending = list[tuple[MeterReading, MeterReading | None]]  # new reading, the one it replaces


class MeterLocation:
    """A location with meter mode ``manual``."""

    def __init__(self, hass: HomeAssistant, runtime: EvRuntime, sub: ConfigSubentry) -> None:
        self.hass = hass
        self.runtime = runtime
        self.id = sub.subentry_id
        self.name = sub.title
        data = sub.data.get(CONF_METER, {})
        self.decimals = int(data.get(CONF_METER_DECIMALS, DEFAULT_METER_DECIMALS))
        self.store = runtime.store
        initial = data.get(CONF_METER_INITIAL)
        self.initial = None if initial is None else Decimal(str(initial))
        self.notify_target: str | None = data.get(CONF_NOTIFY_TARGET) or None
        abs_kwh = data.get(CONF_CHECK_ABS_KWH)
        self.thresholds = Thresholds(
            pct=Decimal(str(data.get(CONF_CHECK_PCT, DEFAULT_CHECK_PCT))),
            abs_kwh=None if abs_kwh is None else Decimal(str(abs_kwh)),
            tolerance_kwh=step(self.decimals),
            below_pct=Decimal(str(data.get(CONF_CHECK_BELOW_PCT, DEFAULT_CHECK_BELOW_PCT))),
        )
        self.remind_after = timedelta(hours=data.get(CONF_REMIND_AFTER_H, DEFAULT_REMIND_AFTER_H))
        self.repairs = bool(data.get(CONF_REPAIRS, False))
        self.pending_value: Decimal | None = None  # meter_reading number entity (not stored)
        # Sessions that ended before meter mode was turned on are not "to complete" (finding 7).
        since = self.store.meter_since.setdefault(self.id, dt_util.utcnow().isoformat())
        self.since = to_utc(dt_util.parse_datetime(since) or dt_util.utcnow())
        self._warned_target = False

    # ------------------------------------------------------------------ views
    def _metered(
        self, records: list[StoredSession], with_linked: bool = False
    ) -> list[StoredSession]:
        """Sessions since meter mode was turned on; ``with_linked``: older ones with a reading.

        Only the export takes the older ones (plan 02, 8.2: old readings meet imported
        sessions); "to complete", reminders and the target of a reading keep the ``since`` cut.
        """
        linked = {r.session_id for r in self.store.readings(self.id)} if with_linked else set()
        return [
            r
            for r in records
            if to_utc(r.session.end or r.session.start) >= self.since
            or r.session.session_id in linked
        ]

    def sessions(self) -> list[StoredSession]:
        """Finished sessions at this location since meter mode was turned on."""
        return self._metered(self.store.query(location_ids={self.id}, live_only=True))

    def last_value(self) -> Decimal | None:
        """Last reading, else the initial reading."""
        last = last_reading(self.store.readings(self.id))
        return self.initial if last is None else last.value_kwh

    def meter_kwh(self, session_id: str) -> Decimal | None:
        """End − start reading; None while one is missing."""
        start = self.store.session_reading(session_id, ReadingKind.START)
        end = self.store.session_reading(session_id, ReadingKind.END)
        return None if start is None or end is None else end.value_kwh - start.value_kwh

    def status(self, rec: StoredSession) -> str:
        """``to_complete`` or the meter mark."""
        if self.meter_kwh(rec.session.session_id) is None:
            return TO_COMPLETE
        return rec.meter_mark.value

    def missing(self, session_id: str) -> str | None:
        """``start``, ``end`` or ``both`` for a missing reading; None when none is missing."""
        no_start = self.store.session_reading(session_id, ReadingKind.START) is None
        no_end = self.store.session_reading(session_id, ReadingKind.END) is None
        if no_start and no_end:
            return "both"
        return "start" if no_start else "end" if no_end else None

    def meter_object(self, rec: StoredSession) -> dict[str, Any]:
        """The ``meter`` object of a ``get_sessions`` row (plan v0.3, N3)."""
        sid = rec.session.session_id

        def point(kind: ReadingKind) -> dict[str, Any] | None:
            r = self.store.session_reading(sid, kind)
            if r is None:
                return None
            return {
                "reading_id": r.reading_id,
                "value_kwh": float(round(r.value_kwh, 3)),
                "at": r.ts.isoformat(),
            }

        kwh = self.meter_kwh(sid)
        return {
            "start": point(ReadingKind.START),
            "end": point(ReadingKind.END),
            "kwh": None if kwh is None else float(round(kwh, 3)),
            "status": self.status(rec),
            "missing": self.missing(sid),
        }

    def divergent(self) -> list[StoredSession]:
        """Divergent live sessions here (Repairs issues), older ones with readings included."""
        records = self.store.query(location_ids={self.id})
        return [r for r in records if r.meter_mark is MeterMark.DIVERGENT and not _quiet(r)]

    def to_complete(self) -> list[StoredSession]:
        """Finished sessions with a missing reading."""
        return [r for r in self.sessions() if self.status(r) == TO_COMPLETE]

    def rows(
        self, start: datetime | None = None, end: datetime | None = None, live_only: bool = False
    ) -> list[ExportRow]:
        """Export rows of metered sessions that started in ``[start, end)``."""
        # ponytail: O(sessions × readings) per call; index readings by session if it grows.
        out = []
        records = self.store.query(
            location_ids={self.id}, start=start, end=end, live_only=live_only
        )
        for rec in self._metered(records, with_linked=True):
            s = rec.session
            meter = self.meter_kwh(s.session_id)
            check = None if meter is None else cross_check(meter, s.energy_kwh, self.thresholds)
            out.append(
                ExportRow(
                    session_id=s.session_id,
                    start=dt_util.as_local(s.start),
                    end=None if s.end is None else dt_util.as_local(s.end),
                    meter_kwh=meter,
                    car_kwh=s.energy_kwh,
                    diff_pct=None if check is None else check.diff_pct,
                    cost=None if s.cost is None else s.cost.total,
                    status=self.status(rec),
                    source=session_source(s),
                )
            )
        return out

    def _live(self) -> list[Session]:
        return [
            live
            for v in self.runtime.vehicles.values()
            if (live := v.live()) is not None and v.location_id == self.id
        ]

    def target(self, kind: ReadingKind) -> str | None:
        """Session that a start / end reading without a session id belongs to.

        Start: the session in progress here, else the latest finished one without a start
        reading. End: the latest finished one without an end reading.
        """
        if kind is ReadingKind.START:
            for live in self._live():
                if self.store.session_reading(live.session_id, kind) is None:
                    return live.session_id
        for rec in reversed(self.sessions()):
            if self.store.session_reading(rec.session.session_id, kind) is None:
                return rec.session.session_id
        return None

    def _session(self, session_id: str) -> Session | None:
        """A finished or live session at this location (finding 9)."""
        rec = self.store.session(session_id)
        if rec is not None:
            return rec.session if rec.session.location_id == self.id else None
        return next((s for s in self._live() if s.session_id == session_id), None)

    def _history(self, without: set[str] | None = None) -> list[MeterReading]:
        """Readings for validation; the initial reading counts as the oldest one."""
        out = [r for r in self.store.readings(self.id) if r.reading_id not in (without or set())]
        if self.initial is not None:
            first = datetime.min.replace(tzinfo=UTC)
            out.append(MeterReading(self.id, ReadingKind.STANDALONE, self.initial, first))
        return out

    def _car_kwh(self, session_id: str | None) -> Decimal | None:
        session = self._session(session_id) if session_id else None
        return None if session is None else session.energy_kwh

    # ------------------------------------------------------------------ writes
    def _prepare(
        self,
        kind: ReadingKind,
        value: Decimal,
        *,
        session_id: str | None = None,
        ts: datetime | None = None,
        note: str = "",
        meter_swap: bool = False,
        source: str = "action",
        pending: Pending | None = None,
    ) -> tuple[MeterReading, MeterReading | None, list[str]]:
        """Check one reading (nothing stored). ``pending``: readings stored in the same call."""
        pending = pending or []
        value = clean_kwh(value, self.decimals)
        if (
            kind is not ReadingKind.STANDALONE
            and session_id is None
            and (session_id := self.target(kind)) is None
        ):
            raise MeterError("no_session_to_complete")
        if session_id is not None:
            if (session := self._session(session_id)) is None:
                raise MeterError("unknown_session")
            if ts is None and kind is not ReadingKind.STANDALONE:
                # Session time, not entry time, so back-fills keep the chain order (finding 3).
                ts = session.start if kind is ReadingKind.START else session.end
        reading = MeterReading(
            self.id, kind, value, ts or dt_util.utcnow(), session_id, note, meter_swap, source
        )
        old = (
            self.store.session_reading(session_id, kind)
            if session_id and kind is not ReadingKind.STANDALONE
            else None
        )
        replaced = {o.reading_id for o in (old, *(o for _, o in pending)) if o is not None}
        history = self._history(replaced) + [r for r, _ in pending]
        warnings = validate(reading, history, self._car_kwh(session_id), self.thresholds)
        return reading, old, warnings

    def _commit(self, session_id: str | None, items: Pending) -> None:
        before = self.meter_kwh(session_id) if session_id else None
        for reading, old in items:
            if old is not None:
                self.store.meter_readings.remove(old)
            self.store.meter_readings.append(reading)
        self.changed(session_id, before)

    def add_reading(
        self, kind: ReadingKind, value: Decimal, **kwargs: Any
    ) -> tuple[MeterReading, list[str]]:
        """Validate and store a reading; a new start / end replaces the session's old one."""
        reading, old, warnings = self._prepare(kind, value, **kwargs)
        self._commit(reading.session_id, [(reading, old)])
        return reading, warnings

    def set_session(
        self, session_id: str, start: Decimal | None, end: Decimal | None
    ) -> list[str]:
        """Start and / or end reading of one session: both are checked before either is stored."""
        items: Pending = []
        warnings: list[str] = []
        for kind, value in ((ReadingKind.START, start), (ReadingKind.END, end)):
            if value is not None:
                reading, old, w = self._prepare(kind, value, session_id=session_id, pending=items)
                items.append((reading, old))
                warnings += w
        if items:
            self._commit(session_id, items)
        return warnings

    def edit_reading(self, reading: MeterReading, **changes: Any) -> list[str]:
        """Change value / ts / note / meter_swap of a reading."""
        changes = {k: v for k, v in changes.items() if v is not None}
        if "value_kwh" in changes:
            changes["value_kwh"] = clean_kwh(changes["value_kwh"], self.decimals)
        new = dataclasses.replace(reading, **changes)
        warnings = validate(new, self._history(), self._car_kwh(new.session_id), self.thresholds)
        sid = new.session_id
        before = self.meter_kwh(sid) if sid else None
        self.store.meter_readings[self.store.meter_readings.index(reading)] = new
        self.changed(sid, before)
        return warnings

    def delete_reading(self, reading: MeterReading) -> None:
        """Remove a reading."""
        self.store.meter_readings.remove(reading)
        self.changed(reading.session_id)

    def match(
        self, start: datetime, end: datetime, window: timedelta, dry_run: bool = True
    ) -> dict[str, Any]:
        """Link standalone readings in ``[start, end)`` to the one session near them (8.2).

        Start candidate: session start in ``[ts - window, ts + window]``; end candidate: session
        end in the same range. A link needs exactly one candidate, no reading of that kind on
        the session, and no other reading of the call on the same candidate. A session that is
        both a start and an end candidate counts once, as the nearer one (a tie keeps both).

        Reason of a reading that is not linked, first that applies: ``no_candidate``,
        ``several_candidates``, ``has_reading`` (the session has a reading of that kind),
        ``same_candidate`` (another reading with a single candidate claims the same one; a
        reading with several candidates claims nothing), else the validation key. Each linked
        item has ``check``: the cross-check once the session has both readings, else None.

        A reading with no candidate here looks, by the same rules, at the imported sessions of
        any vehicle at ``unknown`` (not manual). A link moves such a session to this location
        (``relocate`` in the item), priced with today's price here.
        """
        lo, hi = to_utc(start), to_utc(end)
        loose = sorted(
            (
                r
                for r in self.store.readings(self.id)
                if r.kind is ReadingKind.STANDALONE and lo <= to_utc(r.ts) < hi
            ),
            key=lambda r: to_utc(r.ts),
        )
        # ponytail: O(readings × sessions); fine for years of one location.
        done = [r.session for r in self.store.query(location_ids={self.id}) if r.session.end]
        unknown = [
            r.session
            for r in self.store.query(location_ids={LOCATION_UNKNOWN})
            if r.session.end
            and SessionFlag.IMPORTED in r.session.flags
            and SessionFlag.MANUAL not in r.session.flags
        ]

        def near(ts: datetime, sessions: list[Session]) -> list[tuple[str, ReadingKind]]:
            cands = []
            for s in sessions:
                a, b = to_utc(s.start), to_utc(s.end or s.start)
                kinds = []
                if ts - window <= a <= ts + window:
                    kinds.append((abs(ts - a), ReadingKind.START))
                if ts - window <= b <= ts + window:
                    kinds.append((abs(ts - b), ReadingKind.END))
                # A session shorter than the window holds both: the nearer end wins (tie: both).
                if len(kinds) == 2 and kinds[0][0] != kinds[1][0]:
                    kinds = [min(kinds)]
                cands += [(s.session_id, kind) for _, kind in kinds]
            return cands

        found: dict[str, list[tuple[str, ReadingKind]]] = {}
        for r in loose:
            ts = to_utc(r.ts)
            found[r.reading_id] = near(ts, done) or near(ts, unknown)
        moving = {s.session_id: s for s in unknown}

        def car_kwh(sid: str) -> Decimal | None:  # a moving session is not here yet
            return moving[sid].energy_kwh if sid in moving else self._car_kwh(sid)

        claims = [c[0] for c in found.values() if len(c) == 1]
        history = self._history()
        linked: list[dict[str, Any]] = []
        not_linked: list[dict[str, Any]] = []
        links: Pending = []
        for r in loose:
            cands = found[r.reading_id]
            item: dict[str, Any] = {
                "reading_id": r.reading_id,
                "ts": dt_util.as_local(r.ts).isoformat(),
                "candidates": [{"session_id": sid, "kind": k.value} for sid, k in cands],
            }
            reason = None
            if not cands:
                reason = "no_candidate"
            elif len(cands) > 1:
                reason = "several_candidates"
            elif self.store.session_reading(*cands[0]) is not None:
                reason = "has_reading"
            elif claims.count(cands[0]) > 1:
                reason = "same_candidate"
            if reason is None:
                sid, kind = cands[0]
                new = dataclasses.replace(r, kind=kind, session_id=sid)
                try:
                    item["warnings"] = validate(new, history, car_kwh(sid), self.thresholds)
                except MeterError as err:
                    reason = err.key
                else:
                    history = [new if h.reading_id == r.reading_id else h for h in history]
                    links.append((new, r))
                    if sid in moving:
                        item["relocate"] = {"from": LOCATION_UNKNOWN, "to": self.id}
                    linked.append(item | {"session_id": sid, "kind": kind.value})
                    continue
            not_linked.append(item | {"reason": reason})
        by_ts = sorted(history, key=lambda h: to_utc(h.ts))
        for item in linked:
            sid = item["session_id"]
            pair = {h.kind: h for h in by_ts if h.session_id == sid}  # latest of each kind
            first, last = pair.get(ReadingKind.START), pair.get(ReadingKind.END)
            car = car_kwh(sid)
            item["check"] = (
                None
                if first is None or last is None or car is None
                else check_dict(cross_check(last.value_kwh - first.value_kwh, car, self.thresholds))
            )
        relocated = {i["session_id"] for i in linked if "relocate" in i}
        if not dry_run and links:
            sessions = {new.session_id for new, _ in links}
            before = {sid: self.meter_kwh(sid) for sid in sessions if sid}
            for new, old in links:
                self.store.meter_readings[self.store.meter_readings.index(old)] = new
            for sid in relocated:
                self.runtime.relocate(self.store.session(sid), self.id)
            for sid, value in before.items():
                self.changed(sid, value)
            if relocated:
                backfill.async_write(self.runtime)  # their hours join this location's series
        return {
            "dry_run": dry_run,
            "linked": linked,
            "not_linked": not_linked,
            "counts": {
                "linked": len(linked),
                "not_linked": len(not_linked),
                "relocated": len(relocated),
            },
        }

    def accept(self, session_id: str) -> bool:
        """Mark a divergent session as accepted; False (no change) when it is not divergent."""
        if (rec := self.store.session(session_id)) is None:
            raise MeterError("unknown_session")
        if rec.meter_mark is not MeterMark.DIVERGENT:
            return False
        rec.meter_mark = MeterMark.ACCEPTED
        ir.async_delete_issue(self.hass, DOMAIN, ISSUE_PREFIX + session_id)
        self.clear_pushes(session_id, {"check"})
        self.store.schedule_save()
        self.runtime.async_notify()
        return True

    def changed(self, session_id: str | None, before: Decimal | None = None) -> CheckResult | None:
        """Re-check a session after its readings changed; save and update the entities."""
        result = None
        if session_id:
            if self.meter_kwh(session_id) is not None:
                self.clear_pushes(session_id, {"start", "end"})  # finding 14
            result = self._evaluate(session_id, before)
        self.store.schedule_save()
        self._refresh_persistent()
        self.runtime.async_notify()
        return result

    def check(self, session_id: str) -> CheckResult | None:
        """Cross-check result of a finished session (None while to complete)."""
        rec = self.store.session(session_id)
        meter = self.meter_kwh(session_id)
        if rec is None or meter is None:
            return None
        return cross_check(meter, rec.session.energy_kwh, self.thresholds)

    def _evaluate(self, session_id: str, before: Decimal | None) -> CheckResult | None:
        """Mark, cost and alerts; an imported or manual session gets no push and no issue (7)."""
        if (rec := self.store.session(session_id)) is None:
            return None  # session in progress: checked at its end
        meter = self.meter_kwh(session_id)
        if SessionFlag.COST_CORRECTED not in rec.session.flags:
            rec.session.cost = priced(rec.session, rec.price_per_kwh, meter)
        issue = ISSUE_PREFIX + session_id
        result = self.check(session_id)
        if result is None or result.ok:
            rec.meter_mark = MeterMark.NONE if result is None else MeterMark.VERIFIED
            ir.async_delete_issue(self.hass, DOMAIN, issue)
            self.clear_pushes(session_id, {"check"})
            return result
        if rec.meter_mark in (MeterMark.DIVERGENT, MeterMark.ACCEPTED) and meter == before:
            return result  # same values: no repeat push, "accepted" stays (finding 12)
        rec.meter_mark = MeterMark.DIVERGENT
        if _quiet(rec):
            return result
        self._send(
            "check",
            session_id,
            self._values(rec, result),
            [("FIX", "fix", True), ("ACCEPT", "accept", False)],
        )
        self._issue(rec, result)
        return result

    def _values(self, rec: StoredSession, result: CheckResult) -> dict[str, str]:
        meter = rec.session.energy_kwh + result.diff_kwh
        return {
            "meter": f"{meter:.{self.decimals}f}",
            "car": f"{rec.session.energy_kwh:.2f}",
            "diff": "-" if result.diff_pct is None else f"{result.diff_pct:.1f}",
        }

    def _issue(self, rec: StoredSession, result: CheckResult) -> None:
        if not self.repairs:
            return
        sid = rec.session.session_id
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_PREFIX + sid,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="meter_divergent",
            translation_placeholders={"location": self.name, "session": sid[:8]}
            | self._values(rec, result),
            config_entry_id=self.runtime.entry.entry_id,
        )

    def recheck(self) -> None:
        """At setup: the marks follow the current thresholds, quietly (no push; "accepted" stays).

        ponytail: one pass over the location's sessions at each setup; store a fingerprint of
        the thresholds and skip the pass when it is the same, if this gets slow.
        """
        changed = False
        for rec in self.store.query(location_ids={self.id}):
            sid = rec.session.session_id
            if rec.meter_mark is MeterMark.ACCEPTED or not rec.session.energy_kwh:
                continue  # accepted by the user, or no car energy: the mark stays
            if (result := self.check(sid)) is None:
                continue  # a reading missing: the mark stays
            mark = MeterMark.VERIFIED if result.ok else MeterMark.DIVERGENT
            if mark is rec.meter_mark:
                continue
            rec.meter_mark, changed = mark, True
            if result.ok:  # its Repairs issue goes in async_sync_meters (not divergent now)
                self.clear_pushes(sid, {"check"})
        if changed:
            self.store.schedule_save()

    def restore(self) -> None:
        """At setup: rebuild the Repairs issues and the persistent notification (finding 6)."""
        now = dt_util.utcnow()
        for tag, info in list(self.store.notifications.items()):
            if info.get("location_id") != self.id:
                continue
            sent = dt_util.parse_datetime(info.get("ts") or "")
            if sent is None or now - to_utc(sent) > TAG_MAX_AGE:
                self.store.notifications.pop(tag)
        for rec in self.divergent():
            if result := self.check(rec.session.session_id):
                self._issue(rec, result)
        self.store.schedule_save()
        self._refresh_persistent()

    # ------------------------------------------------------------------ session hooks
    def on_started(self, session: Session) -> None:
        """Ask for the start reading."""
        value = suggest_start(self.last_value())
        self._send("start", session.session_id, {}, self._value_actions(value), value)

    def on_discarded(self, session_id: str) -> None:
        """A short session was dropped: remove its readings and its start push."""
        readings = [r for r in self.store.meter_readings if r.session_id == session_id]
        for reading in readings:
            self.store.meter_readings.remove(reading)
        self.clear_pushes(session_id, {"start", "end"})
        self.changed(None)

    def on_ended(self, rec: StoredSession) -> None:
        """Ask for the end reading (start + car kWh) unless it exists; check what is there."""
        sid = rec.session.session_id
        if self.store.session_reading(sid, ReadingKind.END) is None:
            start = self.store.session_reading(sid, ReadingKind.START)
            value = suggest_end(
                None if start is None else start.value_kwh, rec.session.energy_kwh, self.decimals
            )
            car = f"{rec.session.energy_kwh:.2f}"
            self._send("end", sid, {"car": car}, self._value_actions(value), value)
        self.changed(sid)

    def check_reminders(self, now: datetime) -> None:
        """One reminder when the end reading is still missing ``remind_after`` after the end.

        Only for sessions that ended less than ``2 × remind_after`` ago: no burst for old ones.
        """
        for rec in self.to_complete():
            s = rec.session
            if rec.reminded or s.end is None:
                continue
            if self.store.session_reading(s.session_id, ReadingKind.END) is not None:
                continue
            if not self.remind_after <= to_utc(now) - to_utc(s.end) < 2 * self.remind_after:
                continue
            rec.reminded = True
            self.store.schedule_save()
            self._send("remind", s.session_id, {}, self._value_actions(None), None, kind="end")

    # ------------------------------------------------------------------ notifications
    def _texts(self) -> dict[str, Any]:
        return _TEXT["pt" if (self.hass.config.language or "").startswith("pt") else "en"]

    def _value_actions(self, value: Decimal | None) -> list[tuple[str, str, bool]]:
        actions = [("ENTER", "enter", True)]
        return actions if value is None else [("USE", "use", False), *actions]

    def _target_ok(self) -> bool:
        if not self.notify_target:
            return False
        if self.hass.services.has_service("notify", self.notify_target):
            return True
        if not self._warned_target:
            _LOGGER.warning("Meter location %s: notify target not found", self.id)
            self._warned_target = True
        return False

    def _notify(self, data: dict[str, Any]) -> None:
        async def call() -> None:
            try:
                await self.hass.services.async_call("notify", str(self.notify_target), data)
            except HomeAssistantError as err:
                # Id and class only: the title and the error text can hold personal data.
                _LOGGER.warning("Meter location %s: push failed: %s", self.id, type(err).__name__)

        self.hass.async_create_task(call(), f"{DOMAIN} meter notification")

    def _send(
        self,
        text_key: str,
        session_id: str,
        values: dict[str, str],
        actions: list[tuple[str, str, bool]],
        value: Decimal | None = None,
        *,
        kind: str | None = None,
    ) -> None:
        """Actionable push to the location's mobile_app target (decision 2); none without one."""
        if not self._target_ok():
            return
        kind = kind or text_key
        tag = f"evcm_{session_id[:12]}_{kind}"
        self.store.notifications[tag] = {
            "session_id": session_id,
            "kind": kind,
            "location_id": self.id,
            "value": None if value is None else str(value),
            "ts": dt_util.utcnow().isoformat(),
        }
        self.store.schedule_save()
        texts = self._texts()
        title, message = texts[text_key]
        shown = "" if value is None else f"{quantize(value, self.decimals)}"
        self._notify(
            {
                "title": title,
                "message": message.format(location=self.name, **values),
                "data": {
                    "tag": tag,
                    "actions": [
                        {
                            "action": f"{ACTION_PREFIX}{verb}_{tag}",
                            "title": texts[label].format(value=shown),
                        }
                        | ({"behavior": "textInput"} if text_input else {})
                        for verb, label, text_input in actions
                    ],
                },
            }
        )

    def clear_pushes(self, session_id: str, kinds: set[str] | None = None) -> None:
        """Forget the session's push tags (of ``kinds``, or all) and clear them on the phone."""
        for tag, info in list(self.store.notifications.items()):
            kind_ok = kinds is None or info.get("kind") in kinds
            if info.get("session_id") == session_id and kind_ok:
                self.store.notifications.pop(tag)
                if self._target_ok():
                    self._notify({"message": "clear_notification", "data": {"tag": tag}})

    def handle_action(self, verb: str, tag: str, info: dict[str, Any], reply: str | None) -> None:
        """A tapped notification action (mobile_app_notification_action event)."""
        sid, kind = info["session_id"], info["kind"]
        try:
            if verb == "ACCEPT":
                self.accept(sid)
            else:
                value = parse_kwh(info.get("value") if verb == "USE" else reply)
                if value is None:
                    raise MeterError("not_a_number")
                reading_kind = ReadingKind.START if kind == "start" else ReadingKind.END
                self.add_reading(reading_kind, value, session_id=sid, source="notification")
        except MeterError as err:
            _LOGGER.warning("Meter action %s refused: %s", verb, err.key)
            if verb != "ACCEPT":  # tell the user and ask again (finding 10)
                texts = self._texts()
                reason = texts["reasons"].get(err.key, texts["reasons"][""])
                self._send(
                    "refused", sid, {"reason": reason}, self._value_actions(None), kind=kind
                )
            return
        self.store.notifications.pop(tag, None)
        self.store.schedule_save()

    def _refresh_persistent(self) -> None:
        """Without a notify target: one persistent notification while sessions are to complete."""
        notification_id = f"{DOMAIN}_meter_{self.id}"
        count = 0 if self.notify_target else len(self.to_complete())
        if count:
            title, message = self._texts()["to_complete"]
            persistent_notification.async_create(
                self.hass, message.format(location=self.name, count=count), title, notification_id
            )
        else:
            persistent_notification.async_dismiss(self.hass, notification_id)


async def async_handle_action_event(runtime: EvRuntime, event: Event) -> None:
    """Route an EVCM_* notification action to its meter location; only the phone of an admin.

    HA sets ``event.context`` from the phone registration (its owner), not from the payload. A
    refused action changes nothing, keeps the tag for an administrator and sends no reply push.
    """
    action = str(event.data.get("action", ""))
    if not action.startswith(ACTION_PREFIX):
        return
    if not await event_from_admin(runtime.hass, event.context):
        _LOGGER.warning("Meter action refused: the phone owner is not an administrator")
        return
    verb, _, tag = action.removeprefix(ACTION_PREFIX).partition("_")
    info = runtime.store.notifications.get(tag)
    meter = runtime.meters.get(info["location_id"]) if info else None
    if info is not None and meter is not None:
        meter.handle_action(verb, tag, info, event.data.get("reply_text"))


@callback
def async_sync_meters(runtime: EvRuntime) -> None:
    """At setup: restore meter locations; clean up locations whose meter mode went to none."""
    hass, store = runtime.hass, runtime.store
    for meter in runtime.meters.values():
        meter.recheck()  # before the issues are kept or rebuilt
    for location_id in runtime.subentries(SUBENTRY_LOCATION).keys() - runtime.meters.keys():
        store.meter_since.pop(location_id, None)
        for tag, info in list(store.notifications.items()):
            if info.get("location_id") == location_id:
                store.notifications.pop(tag)
        persistent_notification.async_dismiss(hass, f"{DOMAIN}_meter_{location_id}")
        registry = er.async_get(hass)
        for entity in er.async_entries_for_config_entry(registry, runtime.entry.entry_id):
            if (entity.unique_id or "").startswith(f"{location_id}_meter_"):
                registry.async_remove(entity.entity_id)
    keep = {
        ISSUE_PREFIX + rec.session.session_id
        for meter in runtime.meters.values()
        if meter.repairs
        for rec in meter.divergent()
    }
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue_id.startswith(ISSUE_PREFIX) and issue_id not in keep:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
    for meter in runtime.meters.values():
        meter.restore()
    store.schedule_save()
