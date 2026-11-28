"""Charge ETA and alert scheduling.

ETA sources, in order of preference:
1. the car's "fully charged at" time (``car_full_at``);
2. the car's "time to full" in minutes (``car_minutes_to_full``);
   both refer to the car's own charge limit ``car_target_soc`` (default: the requested target).
   For a lower target the remaining time is scaled linearly by SoC;
3. power + usable capacity: ``(target - soc) % × capacity / (power × efficiency)``.

The estimate is linear (no DC taper model); the HA layer recalculates it whenever power or SoC
change. Defaults: 82 kWh gross / 79 kWh usable battery; efficiency 0.95
(AC, measured on a real 2.3 kW session: ~18.3 kWh at the car's input for +22 % SoC).

Alerts (``AlertScheduler``): X minutes before the ETA (several thresholds), target SoC reached,
charging stopped early (below target with the plug still connected), and cable still connected
N minutes after charging ended (public locations by default: avoids idle/minute fees).
Each alert fires at most once per session; ``next_check`` tells the caller when to re-evaluate.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from .models import to_utc

DEFAULT_GROSS_CAPACITY_KWH = 82.0
DEFAULT_USABLE_CAPACITY_KWH = 79.0
DEFAULT_EFFICIENCY = 0.95


class EtaSource(StrEnum):
    """Where an ETA came from."""

    REACHED = "reached"
    CAR_FULL_AT = "car_full_at"
    CAR_TIME_TO_FULL = "car_time_to_full"
    POWER = "power"


@dataclass(frozen=True, slots=True)
class EtaResult:
    """ETA to the target SoC."""

    eta: datetime
    minutes: float
    source: EtaSource


def estimate_eta(
    now: datetime,
    *,
    soc: float | None,
    target_soc: float = 100.0,
    power_kw: float | None = None,
    usable_capacity_kwh: float = DEFAULT_USABLE_CAPACITY_KWH,
    efficiency: float = DEFAULT_EFFICIENCY,
    car_full_at: datetime | None = None,
    car_minutes_to_full: float | None = None,
    car_target_soc: float | None = None,
) -> EtaResult | None:
    """Estimate when ``target_soc`` will be reached (None if not computable)."""
    now = to_utc(now)
    if soc is not None and soc >= target_soc:
        return EtaResult(now, 0.0, EtaSource.REACHED)
    car_target = target_soc if car_target_soc is None else car_target_soc
    car_minutes: float | None = None
    source = EtaSource.CAR_FULL_AT
    if car_full_at is not None and to_utc(car_full_at) > now:
        car_minutes = (to_utc(car_full_at) - now).total_seconds() / 60
    elif car_minutes_to_full is not None and car_minutes_to_full > 0:
        car_minutes = float(car_minutes_to_full)
        source = EtaSource.CAR_TIME_TO_FULL
    if car_minutes is not None and target_soc <= car_target:
        if target_soc < car_target:
            if soc is None or car_target <= soc:
                car_minutes = None
            else:
                car_minutes *= (target_soc - soc) / (car_target - soc)
        if car_minutes is not None:
            return EtaResult(now + timedelta(minutes=car_minutes), car_minutes, source)
    if soc is None or not power_kw or power_kw <= 0 or efficiency <= 0:
        return None
    kwh_needed = (target_soc - soc) / 100 * usable_capacity_kwh
    minutes = kwh_needed / (power_kw * efficiency) * 60
    return EtaResult(now + timedelta(minutes=minutes), minutes, EtaSource.POWER)


class AlertKind(StrEnum):
    """Alert kinds."""

    MINUTES_BEFORE = "minutes_before"
    TARGET_REACHED = "target_reached"
    STOPPED_EARLY = "stopped_early"
    CABLE_STILL_CONNECTED = "cable_still_connected"


@dataclass(frozen=True, slots=True)
class AlertConfig:
    """Which alerts to raise."""

    minutes_before: tuple[int, ...] = (15,)
    target_soc: float | None = None
    stopped_early: bool = True
    stopped_early_margin: float = 2.0  # % below target that counts as "early"
    cable_connected_after_min: int | None = 15
    cable_alert_public_only: bool = True


@dataclass(frozen=True, slots=True)
class ChargeSnapshot:
    """What the scheduler needs to know at ``now``."""

    now: datetime
    charging: bool
    soc: float | None = None
    eta: datetime | None = None
    plug_connected: bool | None = None
    stopped_at: datetime | None = None  # when charging stopped (session not yet ended)
    is_public: bool = False


@dataclass(frozen=True, slots=True)
class Alert:
    """An alert to deliver."""

    kind: AlertKind
    at: datetime
    minutes: int | None = None


@dataclass(slots=True)
class AlertScheduler:
    """Decides which alerts are due; each fires once per session (call ``reset`` on a new one)."""

    config: AlertConfig = field(default_factory=AlertConfig)
    fired: set[str] = field(default_factory=set)

    def reset(self) -> None:
        """Forget fired alerts (new session)."""
        self.fired.clear()

    def _fire(self, key: str, alert: Alert, out: list[Alert]) -> None:
        if key not in self.fired:
            self.fired.add(key)
            out.append(alert)

    def evaluate(self, snap: ChargeSnapshot) -> list[Alert]:
        """Alerts due now."""
        cfg = self.config
        out: list[Alert] = []
        now = to_utc(snap.now)
        if snap.charging and snap.eta is not None:
            remaining = to_utc(snap.eta) - now
            due = sorted(m for m in cfg.minutes_before if remaining <= timedelta(minutes=m))
            if due:
                # Only the tightest threshold is announced; looser ones are marked as done.
                tight = due[0]
                for m in due[1:]:
                    self.fired.add(f"before_{m}")
                self._fire(
                    f"before_{tight}", Alert(AlertKind.MINUTES_BEFORE, now, minutes=tight), out
                )
        target = cfg.target_soc
        if target is not None and snap.soc is not None and snap.soc >= target:
            self._fire("target", Alert(AlertKind.TARGET_REACHED, now), out)
        if (
            cfg.stopped_early
            and not snap.charging
            and snap.stopped_at is not None
            and snap.plug_connected
            and snap.soc is not None
            and snap.soc < (target if target is not None else 100.0) - cfg.stopped_early_margin
        ):
            self._fire("stopped_early", Alert(AlertKind.STOPPED_EARLY, now), out)
        after = cfg.cable_connected_after_min
        if (
            after is not None
            and not snap.charging
            and snap.stopped_at is not None
            and snap.plug_connected
            and (snap.is_public or not cfg.cable_alert_public_only)
            and now - to_utc(snap.stopped_at) >= timedelta(minutes=after)
        ):
            self._fire("cable", Alert(AlertKind.CABLE_STILL_CONNECTED, now, minutes=after), out)
        return out

    def next_check(self, snap: ChargeSnapshot) -> datetime | None:
        """Earliest future instant at which an unfired time-based alert could become due."""
        cfg = self.config
        candidates: list[datetime] = []
        if snap.charging and snap.eta is not None:
            candidates.extend(
                to_utc(snap.eta) - timedelta(minutes=m)
                for m in cfg.minutes_before
                if f"before_{m}" not in self.fired
            )
        if (
            cfg.cable_connected_after_min is not None
            and "cable" not in self.fired
            and not snap.charging
            and snap.stopped_at is not None
            and snap.plug_connected
            and (snap.is_public or not cfg.cable_alert_public_only)
        ):
            candidates.append(
                to_utc(snap.stopped_at) + timedelta(minutes=cfg.cable_connected_after_min)
            )
        now = to_utc(snap.now)
        future = [c for c in candidates if c > now]
        return min(future) if future else None

    def to_dict(self) -> dict[str, Any]:
        """Serialize fired state."""
        return {"fired": sorted(self.fired)}

    @classmethod
    def from_dict(cls, data: dict[str, Any], config: AlertConfig | None = None) -> AlertScheduler:
        """Restore fired state."""
        return cls(config=config or AlertConfig(), fired=set(data.get("fired", [])))


def alert_minutes(values: Iterable[int]) -> tuple[int, ...]:
    """Normalise a minutes-before list (positive, unique, descending)."""
    return tuple(sorted({int(v) for v in values if int(v) > 0}, reverse=True))
