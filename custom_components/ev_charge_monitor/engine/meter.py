"""Meter readings at a location: suggestions, validation, cross-check, month summary, export.

Pure Python (no Home Assistant). See CONTEXT.md (Meter, Cross-check).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Any

from .models import dec_from_str, dt_from_str, dt_to_str, to_utc

DEFAULT_CHECK_PCT = Decimal(20)
DEFAULT_CHECK_BELOW_PCT = Decimal(3)  # as const.DEFAULT_CHECK_BELOW_PCT
MAX_KWH = Decimal(10_000_000)  # same as the dashboard box max


class ReadingKind(StrEnum):
    """What a meter reading is for."""

    START = "start"
    END = "end"
    STANDALONE = "standalone"


class MeterMark(StrEnum):
    """Meter state of a session at a meter location."""

    NONE = "none"  # no cross-check yet (to complete)
    VERIFIED = "verified"
    DIVERGENT = "divergent"
    ACCEPTED = "accepted"


class CheckStatus(StrEnum):
    """Result of a cross-check."""

    OK = "ok"
    METER_BELOW_CAR = "meter_below_car"
    PCT_ABOVE = "pct_above"
    ABS_ABOVE = "abs_above"


class MeterError(ValueError):
    """A reading is refused; ``key`` is a translation key."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


@dataclass(slots=True)
class MeterReading:
    """One value of a location's meter at one time."""

    location_id: str
    kind: ReadingKind
    value_kwh: Decimal
    ts: datetime
    session_id: str | None = None
    note: str = ""
    meter_swap: bool = False
    source: str = "action"  # notification | action | dashboard
    reading_id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def to_dict(self) -> dict[str, Any]:
        """Serialize (Store schema v1)."""
        return {
            "reading_id": self.reading_id,
            "location_id": self.location_id,
            "session_id": self.session_id,
            "kind": self.kind.value,
            "value_kwh": str(self.value_kwh),
            "ts": dt_to_str(self.ts),
            "note": self.note,
            "meter_swap": self.meter_swap,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MeterReading:
        """Deserialize."""
        ts = dt_from_str(data["ts"])
        value = dec_from_str(data["value_kwh"])
        assert ts is not None
        assert value is not None
        return cls(
            reading_id=data["reading_id"],
            location_id=data["location_id"],
            session_id=data.get("session_id"),
            kind=ReadingKind(data["kind"]),
            value_kwh=value,
            ts=ts,
            note=data.get("note", ""),
            meter_swap=data.get("meter_swap", False),
            source=data.get("source", "action"),
        )


@dataclass(frozen=True, slots=True)
class Thresholds:
    """Cross-check limits: percentage (default 20 %) and an optional absolute kWh limit.

    ``tolerance_kwh`` (one meter step) absorbs display rounding before ``meter_below_car``;
    ``below_pct`` (% of the car energy) allows more; the larger of the two counts.
    """

    pct: Decimal = DEFAULT_CHECK_PCT
    abs_kwh: Decimal | None = None
    tolerance_kwh: Decimal = Decimal(0)
    below_pct: Decimal = DEFAULT_CHECK_BELOW_PCT


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Meter vs car: difference in kWh and in % of the car energy."""

    diff_kwh: Decimal
    diff_pct: Decimal | None
    status: CheckStatus

    @property
    def ok(self) -> bool:
        """Inside the thresholds."""
        return self.status is CheckStatus.OK


def quantize(value: Decimal, decimals: int, rounding: str = ROUND_HALF_UP) -> Decimal:
    """Round (half up by default) to the meter's decimals."""
    return value.quantize(Decimal(1).scaleb(-decimals), rounding=rounding)


def step(decimals: int) -> Decimal:
    """One meter step: 0.1 kWh with 1 decimal."""
    return Decimal(1).scaleb(-decimals)


def clean_kwh(value: Decimal, decimals: int) -> Decimal:
    """The one value check for every path: finite, 0..MAX_KWH, quantized to the meter decimals."""
    if not value.is_finite() or not 0 <= value <= MAX_KWH:
        raise MeterError("invalid_value")
    return quantize(value, decimals)


def suggest_start(prev_end: Decimal | None) -> Decimal | None:
    """Start reading suggestion: the last reading of the location."""
    return prev_end


def suggest_end(start: Decimal | None, car_kwh: Decimal, decimals: int = 1) -> Decimal | None:
    """End reading suggestion: start + car kWh, rounded up so "Use" never reads below the car."""
    return None if start is None else quantize(start + car_kwh, decimals, ROUND_CEILING)


def last_reading(
    readings: list[MeterReading], before: datetime | None = None
) -> MeterReading | None:
    """Latest reading (by time), optionally strictly before ``before``."""
    items = [r for r in readings if before is None or to_utc(r.ts) < to_utc(before)]
    return max(items, key=lambda r: to_utc(r.ts), default=None)


def validate(
    reading: MeterReading,
    history: list[MeterReading],
    car_kwh: Decimal | None = None,
    thresholds: Thresholds = Thresholds(),
) -> list[str]:
    """Keep the chain monotonic (unless meter swap); return warning keys.

    ``history`` is the location's readings (the reading itself is ignored). An end reading whose
    meter energy does not match ``car_kwh`` gives the warning ``inconsistent_with_car``.
    Raises ``MeterError("reading_below_previous")``, ``MeterError("reading_above_next")`` or
    ``MeterError("negative_session_energy")`` (end below start of the same session).
    """
    others = [r for r in history if r.reading_id != reading.reading_id]
    prev = last_reading(others, reading.ts)
    if prev is not None and reading.value_kwh < prev.value_kwh and not reading.meter_swap:
        raise MeterError("reading_below_previous")
    later = [r for r in others if to_utc(r.ts) > to_utc(reading.ts)]
    nxt = min(later, key=lambda r: to_utc(r.ts), default=None)
    if nxt is not None and reading.value_kwh > nxt.value_kwh and not nxt.meter_swap:
        raise MeterError("reading_above_next")
    pair = {
        r.kind: r for r in others if reading.session_id and r.session_id == reading.session_id
    } | {reading.kind: reading}
    start, end = pair.get(ReadingKind.START), pair.get(ReadingKind.END)
    if start is None or end is None:
        return []
    if end.value_kwh < start.value_kwh:  # B2: meter swap never gives a negative session
        raise MeterError("negative_session_energy")
    if (
        reading.kind is ReadingKind.END
        and car_kwh is not None
        and not cross_check(end.value_kwh - start.value_kwh, car_kwh, thresholds).ok
    ):
        return ["inconsistent_with_car"]
    return []


def cross_check(
    meter_kwh: Decimal, car_kwh: Decimal, thresholds: Thresholds = Thresholds()
) -> CheckResult:
    """Compare meter energy with car energy (losses are positive when meter > car)."""
    diff = meter_kwh - car_kwh
    pct = diff / car_kwh * 100 if car_kwh else None
    if diff < -max(thresholds.tolerance_kwh, car_kwh * thresholds.below_pct / 100):
        status = CheckStatus.METER_BELOW_CAR
    elif pct is not None and pct > thresholds.pct:
        status = CheckStatus.PCT_ABOVE
    elif thresholds.abs_kwh is not None and diff > thresholds.abs_kwh:
        status = CheckStatus.ABS_ABOVE
    else:
        status = CheckStatus.OK
    return CheckResult(diff, pct, status)


# ---------------------------------------------------------------------------------------- export
@dataclass(frozen=True, slots=True)
class ExportRow:
    """One session of a meter location in a month."""

    session_id: str
    start: datetime
    end: datetime | None
    meter_kwh: Decimal | None
    car_kwh: Decimal
    diff_pct: Decimal | None
    cost: Decimal | None
    status: str  # to_complete | verified | divergent | accepted
    source: str = "live"  # live | imported | manual (rows only; the tables do not change)

    def to_dict(self) -> dict[str, Any]:
        """JSON-friendly row (floats rounded for display)."""

        def num(v: Decimal | None, places: int) -> float | None:
            return None if v is None else float(round(v, places))

        return {
            "session_id": self.session_id,
            "start": self.start.isoformat(),
            "end": None if self.end is None else self.end.isoformat(),
            "meter_kwh": num(self.meter_kwh, 3),
            "car_kwh": num(self.car_kwh, 3),
            "diff_pct": num(self.diff_pct, 1),
            "cost": num(self.cost, 2),
            "status": self.status,
            "source": self.source,
        }


def month_summary(rows: list[ExportRow]) -> dict[str, Any]:
    """Meter kWh, car kWh, average losses %, cost, sessions, divergent, to complete."""
    complete = [r for r in rows if r.meter_kwh is not None]
    meter = sum((r.meter_kwh for r in complete if r.meter_kwh is not None), Decimal(0))
    car_complete = sum((r.car_kwh for r in complete), Decimal(0))
    return {
        "sessions": len(rows),
        "meter_kwh": meter,
        "car_kwh": sum((r.car_kwh for r in rows), Decimal(0)),
        "losses_pct": (meter - car_complete) / car_complete * 100 if car_complete else None,
        "cost": sum((r.cost for r in rows if r.cost is not None), Decimal(0)),
        "divergent": sum(r.status == MeterMark.DIVERGENT for r in rows),
        "to_complete": sum(r.status == "to_complete" for r in rows),
    }


COLUMNS = ("Session", "Start", "End", "Meter kWh", "Car kWh", "Difference %", "Cost", "Status")
# Q5: copied tables follow the HA language (CONTEXT.md terms).
COLUMNS_PT = (
    "Sessão",
    "Início",
    "Fim",
    "Contador kWh",
    "Carro kWh",
    "Diferença %",
    "Custo",
    "Estado",
)
STATUS_PT = {
    "verified": "Verificada",
    "divergent": "Divergente",
    "accepted": "Aceite",
    "to_complete": "Por completar",
}


def _labels(lang: str) -> tuple[tuple[str, ...], dict[str, str]]:
    return (COLUMNS_PT, STATUS_PT) if lang.startswith("pt") else (COLUMNS, {})


def _cells(row: ExportRow, sep: str, fmt_dt: Any, status: dict[str, str]) -> list[str]:
    def num(v: Decimal | None, places: int) -> str:
        return "" if v is None else f"{round(v, places):.{places}f}".replace(".", sep)

    return [
        row.session_id[:8],
        fmt_dt(row.start),
        "" if row.end is None else fmt_dt(row.end),
        num(row.meter_kwh, 3),
        num(row.car_kwh, 3),
        num(row.diff_pct, 1),
        num(row.cost, 2),
        status.get(row.status, row.status),
    ]


def _fmt(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%d %H:%M")


def to_tsv(
    rows: list[ExportRow], decimal_sep: str = ".", fmt_dt: Any = _fmt, lang: str = "en"
) -> str:
    """Tab-separated text (header + rows), for spreadsheets and email."""
    columns, status = _labels(lang)
    lines = ["\t".join(columns), *("\t".join(_cells(r, decimal_sep, fmt_dt, status)) for r in rows)]
    return "\n".join(lines) + "\n"


def to_markdown(
    rows: list[ExportRow], decimal_sep: str = ".", fmt_dt: Any = _fmt, lang: str = "en"
) -> str:
    """Markdown table (header + rows); numbers right-aligned."""
    columns, status = _labels(lang)
    align = ["---", "---", "---", "---:", "---:", "---:", "---:", "---"]
    lines = [
        "| " + " | ".join(columns) + " |",
        "| " + " | ".join(align) + " |",
        *("| " + " | ".join(_cells(r, decimal_sep, fmt_dt, status)) + " |" for r in rows),
    ]
    return "\n".join(lines) + "\n"
