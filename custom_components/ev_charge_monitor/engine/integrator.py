"""Energy integrator: left Riemann sum of charging power into kWh.

Rules:
- *Left* method: the power reported at ``t_i`` holds until the next sample ``t_{i+1}``. Home
  Assistant records only changes, so a long interval between two valid samples is normal (constant
  power) and is integrated in full.
- ``tick(now)`` integrates the current power up to ``now`` without a new sample (the HA layer calls
  it every ``max_sub_interval``, e.g. 60 s, so live sensors move while the car reports constant
  power).
  Ticks do not change the result of a left Riemann sum, only when it becomes visible.
- An *unavailable* stretch (value ``None``/``"unavailable"``/``"unknown"``) of at most ``max_gap``
  (10 min) is bridged with the last known power. A longer stretch is not integrated at all and is
  added to ``gaps_min``.
- ``pause``/``resume`` stop integration while the session is not charging (debounce/merge windows).
- Every integrated interval is appended to ``segments`` (consecutive equal-power intervals are
  coalesced), the per-sample timeline used for tariff splitting.
"""

from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from .models import EnergySegment, dt_from_str, dt_to_str, energy_kwh, to_utc

UNAVAILABLE_VALUES = frozenset({"unavailable", "unknown", "none", ""})

_UNIT_FACTORS = {"w": Decimal("0.001"), "kw": Decimal(1), "mw": Decimal(1000)}


def to_kw(value: float | int | str | Decimal | None, unit: str = "W") -> Decimal | None:
    """Convert a raw power state to kW. Returns None for unavailable/unknown/unparsable values.

    Negative values (discharge/V2L) are clamped to 0.
    """
    if value is None:
        return None
    if isinstance(value, str):
        if value.strip().casefold() in UNAVAILABLE_VALUES:
            return None
        try:
            number = Decimal(value.strip())
        except InvalidOperation:
            return None
    else:
        number = Decimal(str(value))
    if not number.is_finite():
        return None
    try:
        factor = _UNIT_FACTORS[unit.strip().casefold()]
    except KeyError as err:
        raise ValueError(f"unsupported power unit: {unit!r}") from err
    return max(number * factor, Decimal(0))


class EnergyIntegrator:
    """Left Riemann integrator of power (kW) over time, with gap handling."""

    def __init__(self, max_gap: timedelta = timedelta(minutes=10)) -> None:
        """Create an empty integrator."""
        self.max_gap = max_gap
        self.energy_kwh = Decimal(0)
        self.gap_seconds = Decimal(0)
        self.peak_kw = Decimal(0)
        self.segments: list[EnergySegment] = []
        self._last_ts: datetime | None = None  # integrated up to here
        self._last_kw: Decimal | None = None  # last known power
        self._unavailable_since: datetime | None = None
        self._paused = False

    # ------------------------------------------------------------------ properties
    @property
    def gaps_min(self) -> Decimal:
        """Minutes not integrated because power was unavailable for longer than ``max_gap``."""
        return self.gap_seconds / 60

    @property
    def last_ts(self) -> datetime | None:
        """Time up to which energy has been integrated (or last seen while paused)."""
        return self._last_ts

    @property
    def last_kw(self) -> Decimal | None:
        """Last known power in kW."""
        return self._last_kw

    @property
    def is_unavailable(self) -> bool:
        """True while the power source is unavailable."""
        return self._unavailable_since is not None

    @property
    def is_paused(self) -> bool:
        """True while integration is paused."""
        return self._paused

    # ------------------------------------------------------------------ feeding
    def add(self, ts: datetime, value: float | int | str | Decimal | None, unit: str = "W") -> None:
        """Feed a power sample. ``None``/unavailable strings mark the source unavailable."""
        self.add_kw(ts, to_kw(value, unit))

    def add_kw(self, ts: datetime, kw: Decimal | None) -> None:
        """Feed a power sample already in kW (None = unavailable)."""
        ts = to_utc(ts)
        if self._last_ts is not None and ts < self._last_ts:
            return  # out-of-order sample: ignore
        if kw is not None and not self._paused:
            self.peak_kw = max(self.peak_kw, kw)
        if self._last_ts is None:
            self._last_ts = ts
            if kw is None:
                self._unavailable_since = ts
            else:
                self._last_kw = kw
            return
        if self._paused:
            self._last_ts = ts
            if kw is None:
                if self._unavailable_since is None:
                    self._unavailable_since = ts
            else:
                self._unavailable_since = None
                self._last_kw = kw
            return
        if self._unavailable_since is not None:
            if kw is None:
                return
            self._close_gap(ts)
            self._last_kw = kw
            return
        self._integrate_to(ts)
        if kw is None:
            self._unavailable_since = ts
        else:
            self._last_kw = kw

    def tick(self, now: datetime) -> None:
        """Integrate the current power up to ``now`` (max sub-interval support)."""
        now = to_utc(now)
        if self._paused or self._unavailable_since is not None or self._last_ts is None:
            return
        self._integrate_to(now)

    def mark_unavailable(self, ts: datetime) -> None:
        """Mark the source unavailable from ``ts`` (e.g. Home Assistant was down for a restart)."""
        ts = to_utc(ts)
        if self._unavailable_since is not None:
            return
        if not self._paused and self._last_ts is not None:
            self._integrate_to(ts)
        self._unavailable_since = ts if self._last_ts is None else max(ts, self._last_ts)

    def pause(self, ts: datetime) -> None:
        """Stop integrating at ``ts`` (energy up to ``ts`` is counted)."""
        ts = to_utc(ts)
        if self._paused:
            return
        if self._last_ts is not None:
            if self._unavailable_since is not None:
                self._close_gap(ts)
                self._unavailable_since = ts  # still unavailable, gap so far accounted
            else:
                self._integrate_to(ts)
        self._paused = True

    def resume(self, ts: datetime) -> None:
        """Resume integrating from ``ts`` with the last known power."""
        ts = to_utc(ts)
        if not self._paused:
            return
        self._paused = False
        if self._last_ts is None or ts > self._last_ts:
            self._last_ts = ts
        if self._unavailable_since is not None:
            self._unavailable_since = self._last_ts

    # ------------------------------------------------------------------ internals
    def _close_gap(self, ts: datetime) -> None:
        assert self._unavailable_since is not None
        assert self._last_ts is not None
        gap = ts - self._unavailable_since
        if gap <= self.max_gap:
            self._integrate_to(ts)  # bridge with the last known power
        else:
            self.gap_seconds += Decimal(gap // timedelta(microseconds=1)) / Decimal(1_000_000)
            self._last_ts = max(self._last_ts, ts)
        self._unavailable_since = None

    def _integrate_to(self, ts: datetime) -> None:
        assert self._last_ts is not None
        if ts <= self._last_ts:
            return
        kw = self._last_kw
        if kw is not None and kw > 0:
            self.energy_kwh += energy_kwh(kw, self._last_ts, ts)
            last = self.segments[-1] if self.segments else None
            if last is not None and last.end == self._last_ts and last.power_kw == kw:
                last.end = ts
            else:
                self.segments.append(EnergySegment(start=self._last_ts, end=ts, power_kw=kw))
        self._last_ts = ts

    # ------------------------------------------------------------------ persistence
    def to_dict(self) -> dict[str, Any]:
        """Serialize the full state."""
        return {
            "max_gap_s": self.max_gap.total_seconds(),
            "energy_kwh": str(self.energy_kwh),
            "gap_seconds": str(self.gap_seconds),
            "peak_kw": str(self.peak_kw),
            "last_ts": dt_to_str(self._last_ts),
            "last_kw": None if self._last_kw is None else str(self._last_kw),
            "unavailable_since": dt_to_str(self._unavailable_since),
            "paused": self._paused,
            "segments": [s.to_dict() for s in self.segments],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EnergyIntegrator:
        """Restore a serialized integrator."""
        obj = cls(max_gap=timedelta(seconds=float(data.get("max_gap_s", 600))))
        obj.energy_kwh = Decimal(data["energy_kwh"])
        obj.gap_seconds = Decimal(data.get("gap_seconds", "0"))
        obj.peak_kw = Decimal(data.get("peak_kw", "0"))
        obj._last_ts = dt_from_str(data.get("last_ts"))
        obj._last_kw = None if data.get("last_kw") is None else Decimal(data["last_kw"])
        obj._unavailable_since = dt_from_str(data.get("unavailable_since"))
        obj._paused = bool(data.get("paused", False))
        obj.segments = [EnergySegment.from_dict(s) for s in data.get("segments", [])]
        return obj
