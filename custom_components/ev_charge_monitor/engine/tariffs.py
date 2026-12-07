"""Tariff periods (Portugal mainland, ERSE BTN) and energy split by period.

Supported tariffs: simple (one period), bi-horário (Vazio / Fora de Vazio) and tri-horário
(Vazio / Cheias / Ponta), each with *ciclo diário* or *ciclo semanal*. A live period reported by
another entity (e.g. a smart-meter reader exposing ``Vazio``/``Ponta``/``Cheias``) is supported
through ``ExternalPeriodTimeline``.

Period tables — source and assumptions
--------------------------------------
Source: ERSE, "Estudo técnico para a atualização dos períodos horários em Portugal continental"
(PDF created 2026-08-05),
https://www.erse.pt/media/nqpn01yb/estudo-t%C3%A9cnico-atualiza%C3%A7%C3%A3o-dos-periodos-hor%C3%A1rios-em-pc.pdf
- current maps: Quadro 2-7 (ciclo diário) and Quadro 2-8 (ciclo semanal), printed pp. 9-10;
- BTN aggregation: Quadro 2-4 and p. 7 (vazio = vazio normal + super vazio; fora de vazio =
  ponta + cheias);
- season rule: p. 7 and footnote 10 (Decreto-Lei n.º 17/96).
Checked on 2026-12-07 against that study. Not checked against the ``ha_erse`` integration.
The older ERSE leaflet "Períodos horários na energia elétrica em Portugal" has two charts that
disagree with the study (tri-hourly daily winter ponta from 08:30; one "Inverno / Verão" chart for
bi-hourly weekly Saturday); the study is used.

New periods (``PERIOD_TABLES_2027``): ERSE approved new BTN bi- and tri-hourly periods, same
study, Quadros 5-5 (BTN bi-horário) and 5-6 (BTN tri-horário), printed p. 75, cross-checked with
the tetra-hourly Quadros 5-1 and 5-2 (printed pp. 71-72). Checked on 2026-12-07. The grid
operator switches each BTN meter on its own date between 2027-07-01 and 2027-12-31 and tells the
customer (ERSE communique 2026-07-31; Q&A Q10). So the date is per tariff:
``Tariff.new_periods_from``; the new tables apply from 00:00 local legal time on that date.

Assumptions:
- Winter/summer periods follow *legal time* (hora legal): summer = while Europe/Lisbon observes
  DST (last Sunday of March to last Sunday of October). Season is decided per instant with
  ``dt.dst()``, so DST change days switch tables at the exact transition.
- Times are local legal time in ``timezone`` (default Europe/Lisbon).
- BTN has no "super vazio": it is included in Vazio.
- Weekly cycle uses the weekday only; public holidays are NOT treated as Sundays (ERSE weekly
  cycle is by day of week).
- All boundaries fall on quarter hours (used by the splitter).
"""

import bisect
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise
from typing import Protocol
from zoneinfo import ZoneInfo

from .models import EnergySegment, energy_kwh, require_aware, to_utc


class Period(StrEnum):
    """Tariff period."""

    NORMAL = "normal"  # simple tariff
    VAZIO = "vazio"
    FORA_VAZIO = "fora_vazio"
    CHEIAS = "cheias"
    PONTA = "ponta"


class TariffKind(StrEnum):
    """Tariff structure."""

    SIMPLE = "simple"
    BI = "bi"
    TRI = "tri"


class Cycle(StrEnum):
    """ERSE cycle."""

    DAILY = "daily"
    WEEKLY = "weekly"


class Season(StrEnum):
    """Legal-time season."""

    WINTER = "winter"
    SUMMER = "summer"


class DayType(StrEnum):
    """Day type used by the weekly cycle (daily cycle uses ALL)."""

    ALL = "all"
    WEEKDAY = "weekday"
    SATURDAY = "saturday"
    SUNDAY = "sunday"


type Schedule = tuple[tuple[time, Period], ...]

_V, _FV, _C, _P = Period.VAZIO, Period.FORA_VAZIO, Period.CHEIAS, Period.PONTA


def _sched(*entries: tuple[str, Period]) -> Schedule:
    """Build a schedule: each period holds from its start until the next entry (wraps at 24h)."""
    out = tuple((time.fromisoformat(t), p) for t, p in entries)
    assert out[0][0] == time(0, 0), "schedule must start at 00:00"
    assert list(out) == sorted(out, key=lambda x: x[0]), "schedule must be sorted"
    return out


_ALL_VAZIO = _sched(("00:00", _V))

# fmt: off
PERIOD_TABLES: dict[tuple[TariffKind, Cycle, Season, DayType], Schedule] = {
    # ---- Bi-horário, ciclo diário: Vazio 22:00-08:00 all year.
    (TariffKind.BI, Cycle.DAILY, Season.WINTER, DayType.ALL):
        _sched(("00:00", _V), ("08:00", _FV), ("22:00", _V)),
    (TariffKind.BI, Cycle.DAILY, Season.SUMMER, DayType.ALL):
        _sched(("00:00", _V), ("08:00", _FV), ("22:00", _V)),
    # ---- Bi-horário, ciclo semanal.
    (TariffKind.BI, Cycle.WEEKLY, Season.WINTER, DayType.WEEKDAY):
        _sched(("00:00", _V), ("07:00", _FV)),
    (TariffKind.BI, Cycle.WEEKLY, Season.WINTER, DayType.SATURDAY):
        _sched(("00:00", _V), ("09:30", _FV), ("13:00", _V), ("18:30", _FV), ("22:00", _V)),
    (TariffKind.BI, Cycle.WEEKLY, Season.WINTER, DayType.SUNDAY): _ALL_VAZIO,
    (TariffKind.BI, Cycle.WEEKLY, Season.SUMMER, DayType.WEEKDAY):
        _sched(("00:00", _V), ("07:00", _FV)),
    (TariffKind.BI, Cycle.WEEKLY, Season.SUMMER, DayType.SATURDAY):
        _sched(("00:00", _V), ("09:00", _FV), ("14:00", _V), ("20:00", _FV), ("22:00", _V)),
    (TariffKind.BI, Cycle.WEEKLY, Season.SUMMER, DayType.SUNDAY): _ALL_VAZIO,
    # ---- Tri-horário, ciclo diário.
    (TariffKind.TRI, Cycle.DAILY, Season.WINTER, DayType.ALL):
        _sched(("00:00", _V), ("08:00", _C), ("09:00", _P), ("10:30", _C),
               ("18:00", _P), ("20:30", _C), ("22:00", _V)),
    (TariffKind.TRI, Cycle.DAILY, Season.SUMMER, DayType.ALL):
        _sched(("00:00", _V), ("08:00", _C), ("10:30", _P), ("13:00", _C),
               ("19:30", _P), ("21:00", _C), ("22:00", _V)),
    # ---- Tri-horário, ciclo semanal.
    (TariffKind.TRI, Cycle.WEEKLY, Season.WINTER, DayType.WEEKDAY):
        _sched(("00:00", _V), ("07:00", _C), ("09:30", _P), ("12:00", _C),
               ("18:30", _P), ("21:00", _C)),
    (TariffKind.TRI, Cycle.WEEKLY, Season.WINTER, DayType.SATURDAY):
        _sched(("00:00", _V), ("09:30", _C), ("13:00", _V), ("18:30", _C), ("22:00", _V)),
    (TariffKind.TRI, Cycle.WEEKLY, Season.WINTER, DayType.SUNDAY): _ALL_VAZIO,
    (TariffKind.TRI, Cycle.WEEKLY, Season.SUMMER, DayType.WEEKDAY):
        _sched(("00:00", _V), ("07:00", _C), ("09:15", _P), ("12:15", _C)),
    (TariffKind.TRI, Cycle.WEEKLY, Season.SUMMER, DayType.SATURDAY):
        _sched(("00:00", _V), ("09:00", _C), ("14:00", _V), ("20:00", _C), ("22:00", _V)),
    (TariffKind.TRI, Cycle.WEEKLY, Season.SUMMER, DayType.SUNDAY): _ALL_VAZIO,
}
# fmt: on

# fmt: off
PERIOD_TABLES_2027: dict[tuple[TariffKind, Cycle, Season, DayType], Schedule] = {
    # ---- Bi-horário, ciclo diário: Vazio 22:30-08:30 all year.
    **{(TariffKind.BI, Cycle.DAILY, s, DayType.ALL):
        _sched(("00:00", _V), ("08:30", _FV), ("22:30", _V)) for s in Season},
    # ---- Bi-horário, ciclo semanal (same in both seasons).
    **{(TariffKind.BI, Cycle.WEEKLY, s, DayType.WEEKDAY):
        _sched(("00:00", _FV), ("00:30", _V), ("07:30", _FV)) for s in Season},
    **{(TariffKind.BI, Cycle.WEEKLY, s, DayType.SATURDAY):
        _sched(("00:00", _V), ("17:00", _FV)) for s in Season},
    **{(TariffKind.BI, Cycle.WEEKLY, s, DayType.SUNDAY): _ALL_VAZIO for s in Season},
    # ---- Tri-horário, ciclo diário (same in both seasons).
    **{(TariffKind.TRI, Cycle.DAILY, s, DayType.ALL):
        _sched(("00:00", _V), ("08:30", _C), ("17:30", _P), ("21:30", _C), ("22:30", _V))
        for s in Season},
    # ---- Tri-horário, ciclo semanal: only the weekday Ponta differs by season.
    (TariffKind.TRI, Cycle.WEEKLY, Season.WINTER, DayType.WEEKDAY):
        _sched(("00:00", _C), ("00:30", _V), ("07:30", _C), ("17:00", _P), ("22:00", _C)),
    (TariffKind.TRI, Cycle.WEEKLY, Season.SUMMER, DayType.WEEKDAY):
        _sched(("00:00", _C), ("00:30", _V), ("07:30", _C), ("19:30", _P), ("22:30", _C)),
    **{(TariffKind.TRI, Cycle.WEEKLY, s, DayType.SATURDAY):
        _sched(("00:00", _V), ("17:00", _C)) for s in Season},
    **{(TariffKind.TRI, Cycle.WEEKLY, s, DayType.SUNDAY): _ALL_VAZIO for s in Season},
}
# fmt: on

PERIODS_BY_KIND: dict[TariffKind, tuple[Period, ...]] = {
    TariffKind.SIMPLE: (Period.NORMAL,),
    TariffKind.BI: (Period.VAZIO, Period.FORA_VAZIO),
    TariffKind.TRI: (Period.VAZIO, Period.CHEIAS, Period.PONTA),
}


def season_at(local: datetime) -> Season:
    """Legal-time season of an aware local datetime."""
    dst = local.dst()
    return Season.SUMMER if dst else Season.WINTER


def day_type(local: datetime, cycle: Cycle) -> DayType:
    """Day type for a cycle."""
    if cycle is Cycle.DAILY:
        return DayType.ALL
    wd = local.weekday()
    if wd == 5:
        return DayType.SATURDAY
    if wd == 6:
        return DayType.SUNDAY
    return DayType.WEEKDAY


def _lookup(schedule: Schedule, t: time) -> Period:
    starts = [s for s, _ in schedule]
    idx = bisect.bisect_right(starts, t) - 1
    return schedule[idx][1]


_LABELS: dict[str, Period] = {
    "vazio": Period.VAZIO,
    "super vazio": Period.VAZIO,
    "vazio normal": Period.VAZIO,
    "fora de vazio": Period.FORA_VAZIO,
    "fora vazio": Period.FORA_VAZIO,
    "fora_vazio": Period.FORA_VAZIO,
    "cheias": Period.CHEIAS,
    "cheia": Period.CHEIAS,
    "ponta": Period.PONTA,
    "simples": Period.NORMAL,
    "normal": Period.NORMAL,
}


def parse_period_label(label: str) -> Period:
    """Map an external period label (``Vazio``, ``Fora de Vazio``, ``Ponta``...) to a Period."""
    text = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode()
    key = " ".join(text.replace("_", " ").replace("-", " ").casefold().split())
    if key in _LABELS:
        return _LABELS[key]
    raise ValueError(f"unknown tariff period label: {label!r}")


class PeriodSource(Protocol):
    """Anything that can tell the tariff period at an instant."""

    def period_at(self, dt: datetime) -> Period:
        """Period in force at ``dt``."""
        ...

    def cut_points(self, start: datetime, end: datetime) -> Iterable[datetime]:
        """Instants in ``(start, end)`` where the period may change."""
        ...


@dataclass(frozen=True, slots=True)
class Tariff:
    """A tariff plan with prices per period (€/kWh, any VAT policy chosen by the caller)."""

    kind: TariffKind = TariffKind.SIMPLE
    cycle: Cycle = Cycle.DAILY
    prices: Mapping[Period, Decimal] = field(default_factory=dict)
    timezone: str = "Europe/Lisbon"
    new_periods_from: date | None = None  # local date of the switch to PERIOD_TABLES_2027

    def __post_init__(self) -> None:
        """Validate that prices match the tariff's periods."""
        allowed = set(PERIODS_BY_KIND[self.kind])
        extra = set(self.prices) - allowed
        if extra:
            raise ValueError(f"prices for periods not in a {self.kind} tariff: {sorted(extra)}")

    @property
    def periods(self) -> tuple[Period, ...]:
        """Periods of this tariff."""
        return PERIODS_BY_KIND[self.kind]

    def period_at(self, dt: datetime) -> Period:
        """Period in force at ``dt``."""
        require_aware(dt)
        if self.kind is TariffKind.SIMPLE:
            return Period.NORMAL
        local = dt.astimezone(ZoneInfo(self.timezone))
        key = (self.kind, self.cycle, season_at(local), day_type(local, self.cycle))
        new = self.new_periods_from is not None and local.date() >= self.new_periods_from
        tables = PERIOD_TABLES_2027 if new else PERIOD_TABLES
        return _lookup(tables[key], local.time().replace(tzinfo=None))

    def price(self, period: Period) -> Decimal:
        """Price for a period (KeyError if not configured)."""
        return self.prices[period]

    def price_at(self, dt: datetime) -> Decimal:
        """Price in force at ``dt``."""
        return self.price(self.period_at(dt))

    def cut_points(self, start: datetime, end: datetime) -> Iterable[datetime]:
        """Every UTC quarter hour in ``(start, end)``.

        All ERSE boundaries are on local quarter hours, and Portuguese UTC offsets are whole
        hours, so UTC quarter hours cover every boundary including DST transitions.
        """
        if self.kind is TariffKind.SIMPLE:
            return ()
        return _quarter_hours(start, end)


def _quarter_hours(start: datetime, end: datetime) -> Iterable[datetime]:
    s, end = to_utc(start), to_utc(end)
    t = s.replace(minute=(s.minute // 15) * 15, second=0, microsecond=0) + timedelta(minutes=15)
    while t < end:
        yield t
        t += timedelta(minutes=15)


@dataclass(slots=True)
class ExternalPeriodTimeline:
    """Period as reported live by another entity, recorded as change points."""

    fallback: PeriodSource | None = None
    _times: list[datetime] = field(default_factory=list)
    _periods: list[Period] = field(default_factory=list)

    def record(self, ts: datetime, label: str | Period) -> None:
        """Record that the period is ``label`` from ``ts`` on (labels parsed if strings)."""
        ts = to_utc(ts)
        period = label if isinstance(label, Period) else parse_period_label(label)
        idx = bisect.bisect_right(self._times, ts)
        if idx > 0 and self._times[idx - 1] == ts:
            self._periods[idx - 1] = period
            return
        self._times.insert(idx, ts)
        self._periods.insert(idx, period)

    def period_at(self, dt: datetime) -> Period:
        """Period at ``dt``; before the first record uses ``fallback`` (or raises)."""
        dt = to_utc(dt)
        idx = bisect.bisect_right(self._times, dt) - 1
        if idx >= 0:
            return self._periods[idx]
        if self.fallback is not None:
            return self.fallback.period_at(dt)
        raise LookupError(f"no tariff period known at {dt.isoformat()}")

    def cut_points(self, start: datetime, end: datetime) -> Iterable[datetime]:
        """Recorded change instants in ``(start, end)`` (+ fallback's before the first record)."""
        start, end = to_utc(start), to_utc(end)
        points = [t for t in self._times if start < t < end]
        if self.fallback is not None:
            first = self._times[0] if self._times else end
            points.extend(t for t in self.fallback.cut_points(start, min(first, end)))
        return sorted(set(points))


def split_energy(segments: Sequence[EnergySegment], source: PeriodSource) -> dict[Period, Decimal]:
    """Split the energy of a per-sample timeline by tariff period (exact, by time share)."""
    out: dict[Period, Decimal] = {}
    for seg in segments:
        start, end = to_utc(seg.start), to_utc(seg.end)
        cuts = (to_utc(t) for t in source.cut_points(start, end))
        bounds = [start, *sorted(t for t in cuts if start < t < end), end]
        for a, b in pairwise(bounds):
            if b <= a:
                continue
            period = source.period_at(a)
            out[period] = out.get(period, Decimal(0)) + energy_kwh(seg.power_kw, a, b)
    return out


def cost_by_period(split: Mapping[Period, Decimal], tariff: Tariff) -> dict[Period, Decimal]:
    """Energy cost per period (unrounded)."""
    return {p: kwh * tariff.price(p) for p, kwh in split.items()}


def split_to_dict(split: Mapping[Period, Decimal]) -> dict[str, Decimal]:
    """Convert a split to the ``Session.tariff_split`` representation."""
    return {p.value: kwh for p, kwh in split.items()}
