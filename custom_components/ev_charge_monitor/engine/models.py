"""Data models shared by the engine (pure Python, no Home Assistant imports).

Conventions:
- All datetimes are timezone-aware. Naive datetimes are rejected.
- Energy and money are ``Decimal``. Money is never rounded here; round with
  ``costs.to_cents`` only when presenting a value.
- ``to_dict``/``from_dict`` produce JSON-safe dicts (ISO 8601 strings, Decimals as strings).
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

_MICROS_PER_HOUR = Decimal(3_600_000_000)


def require_aware(dt: datetime) -> datetime:
    """Return ``dt`` or raise if it has no timezone."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"naive datetime not allowed: {dt!r}")
    return dt


def to_utc(dt: datetime) -> datetime:
    """Aware datetime converted to UTC.

    Python subtracts/compares two datetimes sharing the same tzinfo by *wall clock*, which is
    wrong across DST changes; the engine therefore does all arithmetic in UTC.
    """
    return require_aware(dt).astimezone(UTC)


def elapsed(start: datetime, end: datetime) -> timedelta:
    """Real elapsed time between two aware datetimes (DST-safe)."""
    return to_utc(end) - to_utc(start)


def hours_between(start: datetime, end: datetime) -> Decimal:
    """Exact number of hours between two aware datetimes, as Decimal."""
    micros = elapsed(start, end) // timedelta(microseconds=1)
    return Decimal(micros) / _MICROS_PER_HOUR


def energy_kwh(power_kw: Decimal, start: datetime, end: datetime) -> Decimal:
    """Energy of constant ``power_kw`` over ``[start, end)`` (multiply first: fewer roundings)."""
    micros = elapsed(start, end) // timedelta(microseconds=1)
    return power_kw * Decimal(micros) / _MICROS_PER_HOUR


def dt_to_str(dt: datetime | None) -> str | None:
    """Serialize an aware datetime (or None)."""
    return None if dt is None else require_aware(dt).isoformat()


def dt_from_str(value: str | None) -> datetime | None:
    """Parse an ISO 8601 aware datetime (or None)."""
    return None if value is None else require_aware(datetime.fromisoformat(value))


def dec_to_str(value: Decimal | None) -> str | None:
    """Serialize a Decimal (or None)."""
    return None if value is None else str(value)


def dec_from_str(value: str | float | None) -> Decimal | None:
    """Parse a Decimal (or None)."""
    return None if value is None else Decimal(str(value))


class EnergySource(StrEnum):
    """Where a session's energy figure comes from."""

    POWER = "power"
    SOC = "soc"
    MANUAL = "manual"


class SessionFlag(StrEnum):
    """Quality/diagnostic flags attached to a session."""

    GAPS = "gaps"  # power was unavailable for > max gap; that time is not integrated
    MERGED = "merged"  # two charging runs merged into one session
    RESTORED = "restored"  # survived a restart while in progress
    NO_POWER = "no_power"  # no power data; energy estimated from SoC
    NO_SOC = "no_soc"  # SoC unknown at start or end
    PRICE_AT_END = "price_at_end"  # price entity read once, at session end (decision 3)
    IMPORTED = "imported"  # replayed from the recorder history (plan 02)
    MANUAL = "manual"  # added by hand with add_session (plan 02, section 9)
    PRICE_TODAY = "price_today"  # past session priced with today's tariff price (plan 02, Q7.8)
    IMPLAUSIBLE = "implausible"  # imported, average power above the import limit: not counted
    COST_CORRECTED = "cost_corrected"  # cost typed by the user: never priced again
    CONFIRMED = "confirmed"  # implausible, then accepted by the user: never flagged again


def avg_kw(session: Session) -> Decimal | None:
    """Average power over ``[start, end)``; None with no duration."""
    hours = Decimal(elapsed(session.start, session.end or session.start).total_seconds()) / 3600
    return session.energy_kwh / hours if hours > 0 else None


def implausible(session: Session, max_kw: Decimal) -> bool:
    """Energy that the duration cannot hold: average above ``max_kw``, or no duration."""
    if session.energy_kwh <= 0:
        return False
    kw = avg_kw(session)
    return kw is None or kw > max_kw


def counts(session: Session) -> bool:
    """Whether a session counts in totals and statistics (an implausible one does not)."""
    return SessionFlag.IMPLAUSIBLE not in session.flags


def session_source(session: Session) -> str:
    """``manual``, ``imported`` or ``live`` (the ``source`` field of rows, plan 02 Q7.5)."""
    if SessionFlag.MANUAL in session.flags:
        return "manual"
    return "imported" if SessionFlag.IMPORTED in session.flags else "live"


@dataclass(slots=True)
class EnergySegment:
    """Constant power over ``[start, end)``; the unit of the per-sample timeline."""

    start: datetime
    end: datetime
    power_kw: Decimal

    @property
    def kwh(self) -> Decimal:
        """Energy of the segment."""
        return energy_kwh(self.power_kw, self.start, self.end)

    def to_dict(self) -> dict[str, Any]:
        """Serialize."""
        return {
            "start": dt_to_str(self.start),
            "end": dt_to_str(self.end),
            "kw": str(self.power_kw),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EnergySegment:
        """Deserialize."""
        start = dt_from_str(data["start"])
        end = dt_from_str(data["end"])
        assert start is not None
        assert end is not None
        return cls(start=start, end=end, power_kw=Decimal(data["kw"]))


@dataclass(frozen=True, slots=True)
class CostLine:
    """One line of a cost breakdown. ``category`` groups lines (e.g. ceme/opc/taxes/energy)."""

    category: str
    label: str
    amount: Decimal

    def to_dict(self) -> dict[str, Any]:
        """Serialize."""
        return {"category": self.category, "label": self.label, "amount": str(self.amount)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CostLine:
        """Deserialize."""
        return cls(category=data["category"], label=data["label"], amount=Decimal(data["amount"]))


@dataclass(frozen=True, slots=True)
class CostBreakdown:
    """Cost of one session. Monthly fees are kept apart (``monthly_share``) and not in ``total``."""

    lines: tuple[CostLine, ...] = ()
    monthly_share: Decimal = Decimal(0)

    @property
    def total(self) -> Decimal:
        """Session cost without monthly fees."""
        return sum((line.amount for line in self.lines), Decimal(0))

    @property
    def total_with_monthly(self) -> Decimal:
        """Session cost including its pro-rated share of monthly fees."""
        return self.total + self.monthly_share

    def by_category(self) -> dict[str, Decimal]:
        """Sum of amounts per category."""
        out: dict[str, Decimal] = {}
        for line in self.lines:
            out[line.category] = out.get(line.category, Decimal(0)) + line.amount
        return out

    def to_dict(self) -> dict[str, Any]:
        """Serialize."""
        return {
            "lines": [line.to_dict() for line in self.lines],
            "monthly_share": str(self.monthly_share),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CostBreakdown:
        """Deserialize."""
        return cls(
            lines=tuple(CostLine.from_dict(x) for x in data.get("lines", [])),
            monthly_share=Decimal(data.get("monthly_share", "0")),
        )


@dataclass(slots=True)
class Session:
    """A charging session (finished, or a snapshot of one in progress when ``end`` is None)."""

    start: datetime
    end: datetime | None = None
    energy_kwh: Decimal = Decimal(0)
    soc_start: float | None = None
    soc_end: float | None = None
    location_id: str | None = None
    tariff_split: dict[str, Decimal] = field(default_factory=dict)
    cost: CostBreakdown | None = None
    energy_source: EnergySource = EnergySource.POWER
    gaps_min: Decimal = Decimal(0)
    flags: set[str] = field(default_factory=set)
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    soc_energy_kwh: Decimal | None = None  # ΔSoC × usable capacity (validation figure)
    peak_power_kw: Decimal = Decimal(0)
    segments: list[EnergySegment] = field(default_factory=list)  # timeline; optional in storage

    @property
    def duration(self) -> timedelta | None:
        """Session duration (None while in progress)."""
        return None if self.end is None else elapsed(self.start, self.end)

    @property
    def duration_min(self) -> Decimal | None:
        """Session duration in minutes."""
        if self.end is None:
            return None
        return hours_between(self.start, self.end) * 60

    @property
    def soc_gained(self) -> float | None:
        """SoC percentage points gained."""
        if self.soc_start is None or self.soc_end is None:
            return None
        return self.soc_end - self.soc_start

    @property
    def soc_diff_pct(self) -> Decimal | None:
        """Difference of the measured energy vs the SoC-based estimate, in % of the estimate."""
        if not self.soc_energy_kwh:
            return None
        return (self.energy_kwh - self.soc_energy_kwh) / self.soc_energy_kwh * 100

    def to_dict(self, *, include_segments: bool = False) -> dict[str, Any]:
        """Serialize (segments only on request: they can be long)."""
        data: dict[str, Any] = {
            "session_id": self.session_id,
            "start": dt_to_str(self.start),
            "end": dt_to_str(self.end),
            "energy_kwh": str(self.energy_kwh),
            "soc_start": self.soc_start,
            "soc_end": self.soc_end,
            "location_id": self.location_id,
            "tariff_split": {k: str(v) for k, v in self.tariff_split.items()},
            "cost": None if self.cost is None else self.cost.to_dict(),
            "energy_source": self.energy_source.value,
            "gaps_min": str(self.gaps_min),
            "flags": sorted(self.flags),
            "soc_energy_kwh": dec_to_str(self.soc_energy_kwh),
            "peak_power_kw": str(self.peak_power_kw),
        }
        if include_segments:
            data["segments"] = [s.to_dict() for s in self.segments]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Session:
        """Deserialize."""
        start = dt_from_str(data["start"])
        assert start is not None
        cost = data.get("cost")
        return cls(
            session_id=data["session_id"],
            start=start,
            end=dt_from_str(data.get("end")),
            energy_kwh=Decimal(data.get("energy_kwh", "0")),
            soc_start=data.get("soc_start"),
            soc_end=data.get("soc_end"),
            location_id=data.get("location_id"),
            tariff_split={k: Decimal(v) for k, v in data.get("tariff_split", {}).items()},
            cost=None if cost is None else CostBreakdown.from_dict(cost),
            energy_source=EnergySource(data.get("energy_source", EnergySource.POWER)),
            gaps_min=Decimal(data.get("gaps_min", "0")),
            flags=set(data.get("flags", [])),
            soc_energy_kwh=dec_from_str(data.get("soc_energy_kwh")),
            peak_power_kw=Decimal(data.get("peak_power_kw", "0")),
            segments=[EnergySegment.from_dict(s) for s in data.get("segments", [])],
        )
