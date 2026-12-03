"""Charging session detector.

Fed with timestamped samples of the car's sensors (any subset per sample): charging power,
charging status string, plug/connection state and SoC. Fields left as ``None`` in a sample were
not updated; the strings ``unavailable``/``unknown`` mark a field as unknown. Unknown values never
start nor end a session (the last decision holds).

Charging indication (evaluated after each sample):
- plug state is a configured *disconnected* value -> not charging;
- else charging if the status is a configured charging value **or** power >= ``min_power_w``;
- if both status and power are unknown -> no information (state is held).

State machine::

    IDLE --indication--> PENDING --held start_confirm (60 s)--> CHARGING   [STARTED]
    PENDING --indication lost--> IDLE (blip discarded)
    CHARGING --indication lost--> STOPPING (session end time = this instant)
    STOPPING --indication again--> CHARGING (debounce, no event)
    STOPPING --no charge for end_after (3 min)--> PAUSED                  [STOPPED]
    PAUSED --charging again (confirmed) within merge_gap (15 min) of the stop--> CHARGING [RESUMED]
    PAUSED --merge_gap elapsed--> IDLE                                     [ENDED | DISCARDED]
    STOPPING/PAUSED --plug disconnected--> IDLE (no merge possible)         [ENDED | DISCARDED]

A session shorter than ``min_session_kwh`` (0.2 kWh) is DISCARDED instead of ENDED.
``ENDED`` therefore arrives when the plug is removed or 15 min after the stop; ``STOPPED`` is the
early signal for "charging finished" alerts.

Timers are evaluated whenever a sample arrives and on ``tick(now)``; events carry the exact
deadline time, so replaying history gives the same result as live operation.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from .integrator import UNAVAILABLE_VALUES, EnergyIntegrator, to_kw
from .models import (
    EnergySegment,
    EnergySource,
    Session,
    SessionFlag,
    dt_from_str,
    dt_to_str,
    to_utc,
)


def _norm(value: str) -> str:
    return value.strip().casefold()


@dataclass(frozen=True, slots=True)
class DetectorConfig:
    """Detector configuration (defaults match the approved scope)."""

    charging_values: frozenset[str] = frozenset({"charging"})
    plug_connected_values: frozenset[str] = frozenset({"connected"})
    plug_disconnected_values: frozenset[str] = frozenset({"disconnected"})
    min_power_w: Decimal = Decimal(200)
    start_confirm: timedelta = timedelta(seconds=60)
    end_after: timedelta = timedelta(minutes=3)
    merge_gap: timedelta = timedelta(minutes=15)
    min_session_kwh: Decimal = Decimal("0.2")
    max_gap: timedelta = timedelta(minutes=10)
    usable_capacity_kwh: Decimal | None = Decimal(79)

    @classmethod
    def create(
        cls,
        *,
        charging_values: Iterable[str] = ("Charging",),
        plug_connected_values: Iterable[str] = ("Connected",),
        plug_disconnected_values: Iterable[str] = ("Disconnected",),
        **kwargs: Any,
    ) -> DetectorConfig:
        """Build a config, normalising the state strings (case-insensitive matching)."""
        return cls(
            charging_values=frozenset(_norm(v) for v in charging_values),
            plug_connected_values=frozenset(_norm(v) for v in plug_connected_values),
            plug_disconnected_values=frozenset(_norm(v) for v in plug_disconnected_values),
            **kwargs,
        )


@dataclass(frozen=True, slots=True)
class Sample:
    """A (partial) update of the car's sensors. ``None`` = field not updated in this sample."""

    ts: datetime
    power: float | int | str | Decimal | None = None
    status: str | None = None
    plug: str | None = None
    soc: float | int | str | None = None
    power_unit: str = "W"


class Phase(StrEnum):
    """Detector phase."""

    IDLE = "idle"
    PENDING = "pending"
    CHARGING = "charging"
    STOPPING = "stopping"
    PAUSED = "paused"


class EventKind(StrEnum):
    """Detector event kinds."""

    STARTED = "started"
    STOPPED = "stopped"
    RESUMED = "resumed"
    ENDED = "ended"
    DISCARDED = "discarded"


@dataclass(frozen=True, slots=True)
class DetectorEvent:
    """Event emitted by the detector, with a snapshot of the session."""

    kind: EventKind
    ts: datetime
    session: Session


class PlugState(StrEnum):
    """Normalised plug state."""

    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    UNKNOWN = "unknown"


def _parse_soc(value: float | int | str | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, str):
        if _norm(value) in UNAVAILABLE_VALUES:
            return None
        try:
            return float(value)
        except ValueError:
            return None
    return float(value)


@dataclass(slots=True)
class _Active:
    """In-progress session bookkeeping."""

    session_id: str
    start: datetime
    integrator: EnergyIntegrator
    soc_start: float | None
    stop_ts: datetime | None = None
    soc_at_stop: float | None = None
    flags: set[str] = field(default_factory=set)
    confirmed: bool = False


class SessionDetector:
    """Turns car sensor samples into charging sessions."""

    def __init__(self, config: DetectorConfig | None = None) -> None:
        """Create an idle detector."""
        self.config = config or DetectorConfig()
        self.phase = Phase.IDLE
        self._power_kw: Decimal | None = None
        self._status: str | None = None
        self._plug: str | None = None
        self._soc: float | None = None
        self._last_ts: datetime | None = None
        self._pending_since: datetime | None = None
        self._active: _Active | None = None

    # ------------------------------------------------------------------ public API
    @property
    def last_ts(self) -> datetime | None:
        """Timestamp of the last processed sample/tick."""
        return self._last_ts

    @property
    def soc(self) -> float | None:
        """Last known SoC."""
        return self._soc

    @property
    def power_kw(self) -> Decimal | None:
        """Last known charging power in kW."""
        return self._power_kw

    @property
    def plug_state(self) -> PlugState:
        """Normalised plug state."""
        if self._plug is None:
            return PlugState.UNKNOWN
        if self._plug in self.config.plug_disconnected_values:
            return PlugState.DISCONNECTED
        if self._plug in self.config.plug_connected_values:
            return PlugState.CONNECTED
        return PlugState.UNKNOWN

    @property
    def is_charging(self) -> bool:
        """True while a confirmed session is charging (CHARGING or STOPPING debounce)."""
        return self.phase in (Phase.CHARGING, Phase.STOPPING)

    @property
    def stopped_at(self) -> datetime | None:
        """When charging stopped (STOPPING/PAUSED), else None."""
        if self._active is None or self.phase not in (Phase.STOPPING, Phase.PAUSED):
            return None
        return self._active.stop_ts

    def update(self, sample: Sample) -> list[DetectorEvent]:
        """Process one sample; returns the events it caused (in time order)."""
        ts = to_utc(sample.ts)
        if self._last_ts is not None and ts < self._last_ts:
            return []  # out-of-order sample
        events = self._advance(ts)
        self._last_ts = ts
        self._apply_fields(sample, ts)
        events.extend(self._transition(ts))
        return events

    def tick(self, now: datetime) -> list[DetectorEvent]:
        """Advance time without a new sample (timers + integrator max sub-interval)."""
        now = to_utc(now)
        if self._last_ts is not None and now < self._last_ts:
            return []
        if self._active is not None:
            self._active.integrator.tick(now)
        events = self._advance(now)
        self._last_ts = now
        return events

    def current_session(self) -> Session | None:
        """Snapshot of the session in progress (confirmed or pending), or None."""
        if self._active is None:
            return None
        return self._build_session(end=None)

    # ------------------------------------------------------------------ internals
    def _apply_fields(self, sample: Sample, ts: datetime) -> None:
        if sample.power is not None:
            kw = to_kw(sample.power, sample.power_unit)
            self._power_kw = kw
            if self._active is not None:
                self._active.integrator.add_kw(ts, kw)
        if sample.status is not None:
            norm = _norm(sample.status)
            self._status = None if norm in UNAVAILABLE_VALUES else norm
        if sample.plug is not None:
            norm = _norm(sample.plug)
            self._plug = None if norm in UNAVAILABLE_VALUES else norm
        if sample.soc is not None:
            soc = _parse_soc(sample.soc)
            if soc is not None:
                self._soc = soc
                active = self._active
                if active is not None:
                    if active.soc_start is None:
                        active.soc_start = soc
                    if self.phase in (Phase.STOPPING, Phase.PAUSED):
                        # SoC can lag the stop; it cannot rise without charging, so keep the max.
                        prev = active.soc_at_stop
                        active.soc_at_stop = soc if prev is None else max(prev, soc)

    def _indication(self) -> bool | None:
        if self.plug_state is PlugState.DISCONNECTED:
            return False
        votes: list[bool] = []
        if self._status is not None:
            votes.append(self._status in self.config.charging_values)
        if self._power_kw is not None:
            votes.append(self._power_kw * 1000 >= self.config.min_power_w)
        if not votes:
            return None
        return any(votes)

    def _advance(self, now: datetime) -> list[DetectorEvent]:
        """Fire every timer whose deadline is <= now, in order."""
        cfg = self.config
        events: list[DetectorEvent] = []
        ind = self._indication()
        while True:
            active = self._active
            if self.phase is Phase.PENDING and active is not None and ind is True:
                deadline = active.start + cfg.start_confirm
                if now >= deadline:
                    active.confirmed = True
                    self.phase = Phase.CHARGING
                    events.append(self._event(EventKind.STARTED, deadline))
                    continue
            elif self.phase is Phase.STOPPING and active is not None and ind is False:
                assert active.stop_ts is not None
                deadline = active.stop_ts + cfg.end_after
                if now >= deadline:
                    self.phase = Phase.PAUSED
                    events.append(self._event(EventKind.STOPPED, deadline))
                    continue
            elif self.phase is Phase.PAUSED and active is not None:
                assert active.stop_ts is not None
                merge_deadline = active.stop_ts + cfg.merge_gap
                pending = self._pending_since
                if (
                    pending is not None
                    and ind is True
                    and now >= pending + cfg.start_confirm
                    and pending < merge_deadline
                ):
                    self.phase = Phase.CHARGING
                    self._pending_since = None
                    active.flags.add(SessionFlag.MERGED)
                    active.stop_ts = None
                    active.soc_at_stop = None
                    events.append(self._event(EventKind.RESUMED, pending + cfg.start_confirm))
                    continue
                # A resume attempt is only ever started inside the merge window (the window is
                # checked first on every sample), so while one is pending we wait for it.
                if now >= merge_deadline and pending is None:
                    events.append(self._finalize(merge_deadline))
                    continue
            break
        return events

    def _transition(self, ts: datetime) -> list[DetectorEvent]:
        ind = self._indication()
        active = self._active
        match self.phase:
            case Phase.IDLE:
                if ind is True:
                    self._begin_pending(ts)
            case Phase.PENDING:
                if ind is False:
                    self._active = None
                    self.phase = Phase.IDLE
            case Phase.CHARGING:
                if ind is False:
                    assert active is not None
                    self.phase = Phase.STOPPING
                    active.stop_ts = ts
                    active.soc_at_stop = self._soc
                    active.integrator.pause(ts)
                    if self.plug_state is PlugState.DISCONNECTED:
                        return [self._finalize(ts)]
            case Phase.STOPPING:
                assert active is not None
                if ind is True:
                    self.phase = Phase.CHARGING
                    active.stop_ts = None
                    active.soc_at_stop = None
                    active.integrator.resume(ts)
                elif self.plug_state is PlugState.DISCONNECTED:
                    return [self._finalize(ts)]
            case Phase.PAUSED:
                assert active is not None
                if self.plug_state is PlugState.DISCONNECTED:
                    return [self._finalize(ts)]
                if ind is True and self._pending_since is None:
                    self._pending_since = ts
                    active.integrator.resume(ts)
                elif ind is False and self._pending_since is not None:
                    self._pending_since = None
                    active.integrator.pause(ts)
        # A timer may already be due at this very instant (e.g. start_confirm == 0).
        return self._advance(ts)

    def _begin_pending(self, ts: datetime) -> None:
        integrator = EnergyIntegrator(max_gap=self.config.max_gap)
        integrator.add_kw(ts, self._power_kw)
        self._active = _Active(
            session_id=uuid.uuid4().hex,
            start=ts,
            integrator=integrator,
            soc_start=self._soc,
        )
        self._pending_since = None
        self.phase = Phase.PENDING

    def _event(self, kind: EventKind, ts: datetime) -> DetectorEvent:
        return DetectorEvent(kind=kind, ts=ts, session=self._build_session(end=None))

    def _build_session(self, end: datetime | None) -> Session:
        active = self._active
        assert active is not None
        integ = active.integrator
        soc_end = active.soc_at_stop if active.stop_ts is not None else self._soc
        flags = set(active.flags)
        if integ.gap_seconds > 0:
            flags.add(SessionFlag.GAPS)
        session = Session(
            session_id=active.session_id,
            start=active.start,
            end=end,
            energy_kwh=integ.energy_kwh,
            soc_start=active.soc_start,
            soc_end=soc_end,
            gaps_min=integ.gaps_min,
            flags=flags,
            peak_power_kw=integ.peak_kw,
            segments=[EnergySegment(s.start, s.end, s.power_kw) for s in integ.segments],
        )
        cap = self.config.usable_capacity_kwh
        gained = session.soc_gained
        if cap is not None and gained is not None and gained > 0:
            session.soc_energy_kwh = Decimal(str(gained)) / 100 * cap
        if session.soc_start is None or session.soc_end is None:
            session.flags.add(SessionFlag.NO_SOC)
        return session

    def _finalize(self, event_ts: datetime) -> DetectorEvent:
        active = self._active
        assert active is not None
        assert active.stop_ts is not None
        active.integrator.pause(active.stop_ts)
        session = self._build_session(end=active.stop_ts)
        if (
            session.energy_kwh == 0
            and session.soc_energy_kwh is not None
            and not (session.segments)
        ):
            session.energy_kwh = session.soc_energy_kwh
            session.energy_source = EnergySource.SOC
            session.flags.add(SessionFlag.NO_POWER)
        kind = (
            EventKind.ENDED
            if session.energy_kwh >= self.config.min_session_kwh
            else EventKind.DISCARDED
        )
        self._active = None
        self._pending_since = None
        self.phase = Phase.IDLE
        return DetectorEvent(kind=kind, ts=event_ts, session=session)

    # ------------------------------------------------------------------ persistence
    def to_dict(self) -> dict[str, Any]:
        """Serialize the runtime state (not the config)."""
        active = self._active
        return {
            "version": 1,
            "phase": self.phase.value,
            "power_kw": None if self._power_kw is None else str(self._power_kw),
            "status": self._status,
            "plug": self._plug,
            "soc": self._soc,
            "last_ts": dt_to_str(self._last_ts),
            "pending_since": dt_to_str(self._pending_since),
            "active": None
            if active is None
            else {
                "session_id": active.session_id,
                "start": dt_to_str(active.start),
                "integrator": active.integrator.to_dict(),
                "soc_start": active.soc_start,
                "stop_ts": dt_to_str(active.stop_ts),
                "soc_at_stop": active.soc_at_stop,
                "flags": sorted(active.flags),
                "confirmed": active.confirmed,
            },
        }

    @classmethod
    def from_dict(
        cls, data: dict[str, Any], config: DetectorConfig | None = None
    ) -> SessionDetector:
        """Restore after a restart.

        The time between the last processed sample and the next one is treated as an
        *unavailable* stretch of the power source: bridged if <= ``max_gap``, otherwise recorded
        as a gap. An in-progress session is flagged ``restored``.
        """
        det = cls(config)
        det.phase = Phase(data["phase"])
        det._power_kw = None if data.get("power_kw") is None else Decimal(data["power_kw"])
        det._status = data.get("status")
        det._plug = data.get("plug")
        det._soc = data.get("soc")
        det._last_ts = dt_from_str(data.get("last_ts"))
        det._pending_since = dt_from_str(data.get("pending_since"))
        raw = data.get("active")
        if raw is not None:
            start = dt_from_str(raw["start"])
            assert start is not None
            integrator = EnergyIntegrator.from_dict(raw["integrator"])
            mark_at = integrator.last_ts or det._last_ts
            if mark_at is not None:
                integrator.mark_unavailable(mark_at)
            det._active = _Active(
                session_id=raw["session_id"],
                start=start,
                integrator=integrator,
                soc_start=raw.get("soc_start"),
                stop_ts=dt_from_str(raw.get("stop_ts")),
                soc_at_stop=raw.get("soc_at_stop"),
                flags={*raw.get("flags", []), SessionFlag.RESTORED},
                confirmed=bool(raw.get("confirmed", False)),
            )
            # Values seen before the restart are stale until the car reports again.
            det._power_kw = None
        return det


def replay(
    detector: SessionDetector,
    samples: Iterable[Sample],
    *,
    tick_every: timedelta | None = timedelta(seconds=60),
    until: datetime | None = None,
) -> list[DetectorEvent]:
    """Feed samples in time order, ticking every ``tick_every`` between them (like the HA layer).

    ``until`` ticks once more at the end so pending timers fire.
    """
    events: list[DetectorEvent] = []
    for sample in sorted(samples, key=lambda s: s.ts):
        if tick_every is not None and detector.last_ts is not None:
            t = detector.last_ts + tick_every
            while t < sample.ts:
                events.extend(detector.tick(t))
                t += tick_every
        events.extend(detector.update(sample))
    if until is not None:
        if tick_every is not None and detector.last_ts is not None:
            t = detector.last_ts + tick_every
            while t < until:
                events.extend(detector.tick(t))
                t += tick_every
        events.extend(detector.tick(until))
    return events
