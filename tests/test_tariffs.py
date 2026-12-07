"""Tests for ERSE tariff periods and energy split."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from engine.models import EnergySegment, elapsed
from engine.tariffs import (
    PERIOD_TABLES,
    Cycle,
    DayType,
    ExternalPeriodTimeline,
    Period,
    Season,
    Tariff,
    TariffKind,
    cost_by_period,
    parse_period_label,
    season_at,
    split_energy,
    split_to_dict,
)

from .conftest import close

LIS = ZoneInfo("Europe/Lisbon")
BI_D = Tariff(TariffKind.BI, Cycle.DAILY)
BI_W = Tariff(TariffKind.BI, Cycle.WEEKLY)
TRI_D = Tariff(TariffKind.TRI, Cycle.DAILY)
TRI_W = Tariff(TariffKind.TRI, Cycle.WEEKLY)


def local(y: int, mo: int, d: int, h: int, mi: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=LIS)


def test_simple_is_always_normal() -> None:
    t = Tariff()
    assert t.period_at(local(2025, 1, 16, 3)) is Period.NORMAL
    assert t.periods == (Period.NORMAL,)


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        (local(2025, 1, 16, 7, 59), Period.VAZIO),
        (local(2025, 1, 16, 8, 0), Period.FORA_VAZIO),
        (local(2025, 1, 16, 21, 59), Period.FORA_VAZIO),
        (local(2025, 1, 16, 22, 0), Period.VAZIO),
        (local(2026, 7, 15, 8, 0), Period.FORA_VAZIO),  # summer, same hours (legal time)
        (local(2026, 7, 15, 23, 0), Period.VAZIO),
    ],
)
def test_bi_daily(when: datetime, expected: Period) -> None:
    assert BI_D.period_at(when) is expected


def test_period_uses_local_legal_time_not_utc() -> None:
    # 07:30 UTC in July = 08:30 Lisbon (WEST) -> fora de vazio
    assert BI_D.period_at(datetime(2026, 7, 15, 7, 30, tzinfo=UTC)) is Period.FORA_VAZIO
    # 07:30 UTC in January = 07:30 Lisbon (WET) -> vazio
    assert BI_D.period_at(datetime(2025, 1, 16, 7, 30, tzinfo=UTC)) is Period.VAZIO


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        (local(2025, 1, 16, 6, 59), Period.VAZIO),  # Thursday
        (local(2025, 1, 16, 7, 0), Period.FORA_VAZIO),
        (local(2025, 1, 16, 23, 59), Period.FORA_VAZIO),
        (local(2026, 11, 28, 10, 0), Period.FORA_VAZIO),  # Saturday winter
        (local(2026, 11, 28, 14, 0), Period.VAZIO),
        (local(2026, 11, 28, 19, 0), Period.FORA_VAZIO),
        (local(2026, 11, 29, 12, 0), Period.VAZIO),  # Sunday
        (local(2026, 7, 18, 13, 30), Period.FORA_VAZIO),  # Saturday summer
        (local(2026, 7, 18, 15, 0), Period.VAZIO),
    ],
)
def test_bi_weekly(when: datetime, expected: Period) -> None:
    assert BI_W.period_at(when) is expected


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        (local(2025, 1, 16, 8, 30), Period.CHEIAS),
        (local(2025, 1, 16, 9, 30), Period.PONTA),
        (local(2025, 1, 16, 12, 0), Period.CHEIAS),
        (local(2025, 1, 16, 18, 0), Period.PONTA),
        (local(2025, 1, 16, 20, 30), Period.CHEIAS),
        (local(2025, 1, 16, 23, 0), Period.VAZIO),
        (local(2026, 7, 15, 9, 30), Period.CHEIAS),  # summer
        (local(2026, 7, 15, 11, 0), Period.PONTA),
        (local(2026, 7, 15, 20, 0), Period.PONTA),
        (local(2026, 7, 15, 21, 30), Period.CHEIAS),
    ],
)
def test_tri_daily(when: datetime, expected: Period) -> None:
    assert TRI_D.period_at(when) is expected


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        (local(2025, 1, 16, 10, 0), Period.PONTA),
        (local(2025, 1, 16, 13, 0), Period.CHEIAS),
        (local(2025, 1, 16, 19, 0), Period.PONTA),
        (local(2025, 1, 16, 3, 0), Period.VAZIO),
        (local(2026, 11, 28, 10, 0), Period.CHEIAS),  # Saturday
        (local(2026, 11, 29, 10, 0), Period.VAZIO),  # Sunday
        (local(2026, 7, 15, 10, 0), Period.PONTA),
        (local(2026, 7, 15, 19, 0), Period.CHEIAS),  # no evening ponta in summer
    ],
)
def test_tri_weekly(when: datetime, expected: Period) -> None:
    assert TRI_W.period_at(when) is expected


def test_all_tables_present_and_start_at_midnight() -> None:
    for kind in (TariffKind.BI, TariffKind.TRI):
        for cycle in Cycle:
            for season in Season:
                t = Tariff(kind, cycle)
                # every combination resolves for each weekday
                for day in range(7):
                    dt = local(2026, 1 if season is Season.WINTER else 7, 5 + day, 12)
                    assert t.period_at(dt) in t.periods
    assert all(sched[0][0].hour == 0 for sched in PERIOD_TABLES.values())

# Current BTN period tables, written independently of ``PERIOD_TABLES`` from the ERSE study
# "Estudo técnico para a atualização dos períodos horários em Portugal continental" (PDF created
# 2026-08-05), Quadros 2-7 and 2-8 (printed pp. 9-10), with BTN aggregation from Quadro 2-4:
# V = vazio, F = fora de vazio, C = cheias, P = ponta.
_W, _S = Season.WINTER, Season.SUMMER
_BTN_TABLES: dict[tuple[TariffKind, Cycle, Season, DayType], str] = {
    (TariffKind.BI, Cycle.DAILY, _W, DayType.ALL): "V00:00 F08:00 V22:00",
    (TariffKind.BI, Cycle.DAILY, _S, DayType.ALL): "V00:00 F08:00 V22:00",
    (TariffKind.BI, Cycle.WEEKLY, _W, DayType.WEEKDAY): "V00:00 F07:00",
    (TariffKind.BI, Cycle.WEEKLY, _S, DayType.WEEKDAY): "V00:00 F07:00",
    (TariffKind.BI, Cycle.WEEKLY, _W, DayType.SATURDAY): "V00:00 F09:30 V13:00 F18:30 V22:00",
    (TariffKind.BI, Cycle.WEEKLY, _S, DayType.SATURDAY): "V00:00 F09:00 V14:00 F20:00 V22:00",
    (TariffKind.BI, Cycle.WEEKLY, _W, DayType.SUNDAY): "V00:00",
    (TariffKind.BI, Cycle.WEEKLY, _S, DayType.SUNDAY): "V00:00",
    (TariffKind.TRI, Cycle.DAILY, _W, DayType.ALL):
        "V00:00 C08:00 P09:00 C10:30 P18:00 C20:30 V22:00",
    (TariffKind.TRI, Cycle.DAILY, _S, DayType.ALL):
        "V00:00 C08:00 P10:30 C13:00 P19:30 C21:00 V22:00",
    (TariffKind.TRI, Cycle.WEEKLY, _W, DayType.WEEKDAY):
        "V00:00 C07:00 P09:30 C12:00 P18:30 C21:00",
    (TariffKind.TRI, Cycle.WEEKLY, _S, DayType.WEEKDAY): "V00:00 C07:00 P09:15 C12:15",
    (TariffKind.TRI, Cycle.WEEKLY, _W, DayType.SATURDAY): "V00:00 C09:30 V13:00 C18:30 V22:00",
    (TariffKind.TRI, Cycle.WEEKLY, _S, DayType.SATURDAY): "V00:00 C09:00 V14:00 C20:00 V22:00",
    (TariffKind.TRI, Cycle.WEEKLY, _W, DayType.SUNDAY): "V00:00",
    (TariffKind.TRI, Cycle.WEEKLY, _S, DayType.SUNDAY): "V00:00",
}
_LETTER = {
    Period.VAZIO: "V",
    Period.FORA_VAZIO: "F",
    Period.CHEIAS: "C",
    Period.PONTA: "P",
}


def test_period_tables_match_erse_study() -> None:
    assert set(PERIOD_TABLES) == set(_BTN_TABLES)
    for key, sched in PERIOD_TABLES.items():
        ours = " ".join(f"{_LETTER[p]}{t:%H:%M}" for t, p in sched)
        assert ours == _BTN_TABLES[key], key


def test_season_follows_dst_transitions() -> None:
    # 2026-03-29 01:00 UTC: Lisbon goes 01:00 WET -> 02:00 WEST
    assert season_at(datetime(2026, 3, 29, 0, 59, tzinfo=UTC).astimezone(LIS)) is Season.WINTER
    assert season_at(datetime(2026, 3, 29, 1, 0, tzinfo=UTC).astimezone(LIS)) is Season.SUMMER
    # 2026-10-25 01:00 UTC: back to WET
    assert season_at(datetime(2026, 10, 25, 0, 59, tzinfo=UTC).astimezone(LIS)) is Season.SUMMER
    assert season_at(datetime(2026, 10, 25, 1, 0, tzinfo=UTC).astimezone(LIS)) is Season.WINTER


def test_dst_day_tri_daily_switches_table() -> None:
    # Same local clock time, day before vs DST day.
    assert TRI_D.period_at(local(2026, 3, 28, 9, 30)) is Period.PONTA  # winter table
    assert TRI_D.period_at(local(2026, 3, 29, 9, 30)) is Period.CHEIAS  # summer table
    assert TRI_D.period_at(local(2026, 10, 24, 11, 0)) is Period.PONTA  # summer
    assert TRI_D.period_at(local(2026, 10, 25, 11, 0)) is Period.CHEIAS  # winter


def seg(start: datetime, end: datetime, kw: str) -> EnergySegment:
    return EnergySegment(start=start, end=end, power_kw=Decimal(kw))


def test_split_across_period_boundary() -> None:
    split = split_energy([seg(local(2025, 1, 16, 21, 30), local(2025, 1, 16, 22, 30), "2")], BI_D)
    assert split == {Period.FORA_VAZIO: Decimal(1), Period.VAZIO: Decimal(1)}
    assert split_to_dict(split) == {"fora_vazio": Decimal(1), "vazio": Decimal(1)}


def test_split_off_quarter_boundaries() -> None:
    s = seg(local(2025, 1, 16, 21, 50), local(2025, 1, 16, 22, 7), "6")
    split = split_energy([s], BI_D)
    assert close(split[Period.FORA_VAZIO], Decimal(6) * 10 / 60)
    assert close(split[Period.VAZIO], Decimal(6) * 7 / 60)
    assert close(sum(split.values()), s.kwh)


def test_split_on_dst_day_uses_real_duration() -> None:
    # 00:30-01:30 UTC on 2026-03-29 is one real hour (local 00:30 WET -> 02:30 WEST).
    s = seg(datetime(2026, 3, 29, 0, 30, tzinfo=UTC), datetime(2026, 3, 29, 1, 30, tzinfo=UTC), "3")
    split = split_energy([s], TRI_D)
    assert split == {Period.VAZIO: Decimal(3)}
    # 09:00-10:00 UTC: day before = 09:00-10:00 WET (all ponta);
    # DST day = 10:00-11:00 WEST (cheias until 10:30, ponta after).
    before = split_energy(
        [seg(datetime(2026, 3, 28, 9, tzinfo=UTC), datetime(2026, 3, 28, 10, tzinfo=UTC), "2")],
        TRI_D,
    )
    dst_day = split_energy(
        [seg(datetime(2026, 3, 29, 9, tzinfo=UTC), datetime(2026, 3, 29, 10, tzinfo=UTC), "2")],
        TRI_D,
    )
    assert before == {Period.PONTA: Decimal(2)}
    assert dst_day == {Period.CHEIAS: Decimal(1), Period.PONTA: Decimal(1)}


def test_split_autumn_dst_night_has_25_hours() -> None:
    start = local(2026, 10, 24, 22, 0)  # WEST
    end = local(2026, 10, 25, 22, 0)  # WET -> 25 real hours
    assert end - start == timedelta(hours=24)  # Python: same tzinfo = wall clock
    assert elapsed(start, end) == timedelta(hours=25)
    split = split_energy([seg(start, end, "1")], BI_D)
    assert sum(split.values()) == Decimal(25)
    assert split[Period.VAZIO] == Decimal(11)  # 22:00-08:00 includes the repeated hour
    assert split[Period.FORA_VAZIO] == Decimal(14)


def test_cost_by_period() -> None:
    tariff = Tariff(
        TariffKind.BI,
        Cycle.DAILY,
        prices={Period.VAZIO: Decimal("0.10"), Period.FORA_VAZIO: Decimal("0.20")},
    )
    split = {Period.VAZIO: Decimal(10), Period.FORA_VAZIO: Decimal(5)}
    costs = cost_by_period(split, tariff)
    assert costs == {Period.VAZIO: Decimal("1.00"), Period.FORA_VAZIO: Decimal("1.00")}
    assert tariff.price_at(local(2025, 1, 16, 3)) == Decimal("0.10")


def test_tariff_rejects_foreign_period_prices() -> None:
    with pytest.raises(ValueError, match="not in a"):
        Tariff(TariffKind.BI, prices={Period.PONTA: Decimal(1)})


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Vazio", Period.VAZIO),
        ("VAZIO", Period.VAZIO),
        ("Super Vazio", Period.VAZIO),
        ("Fora de Vazio", Period.FORA_VAZIO),
        ("fora_vazio", Period.FORA_VAZIO),
        ("Ponta", Period.PONTA),
        ("  cheias ", Period.CHEIAS),
        ("Simples", Period.NORMAL),
    ],
)
def test_parse_period_label(label: str, expected: Period) -> None:
    assert parse_period_label(label) is expected


def test_parse_period_label_unknown() -> None:
    with pytest.raises(ValueError, match="unknown"):
        parse_period_label("Tarifa 4")


def test_external_timeline_split() -> None:
    tl = ExternalPeriodTimeline()
    tl.record(local(2025, 1, 16, 21, 0), "Cheias")
    tl.record(local(2025, 1, 16, 22, 3), "Vazio")  # meter switched 3 min late
    s = seg(local(2025, 1, 16, 21, 33), local(2025, 1, 16, 22, 33), "6")
    split = split_energy([s], tl)
    assert close(split[Period.CHEIAS], Decimal(3))
    assert close(split[Period.VAZIO], Decimal(3))
    assert tl.period_at(local(2025, 1, 16, 22, 2)) is Period.CHEIAS


def test_external_timeline_fallback_and_errors() -> None:
    tl = ExternalPeriodTimeline()
    with pytest.raises(LookupError):
        tl.period_at(local(2025, 1, 16, 10))
    tl = ExternalPeriodTimeline(fallback=BI_D)
    assert tl.period_at(local(2025, 1, 16, 23)) is Period.VAZIO
    tl.record(local(2025, 1, 17, 0, 0), "Ponta")
    tl.record(local(2025, 1, 17, 0, 0), "Cheias")  # same instant: replaced
    assert tl.period_at(local(2025, 1, 17, 1)) is Period.CHEIAS
    split = split_energy([seg(local(2025, 1, 16, 21, 0), local(2025, 1, 17, 1, 0), "1")], tl)
    assert split == {
        Period.FORA_VAZIO: Decimal(1),
        Period.VAZIO: Decimal(2),
        Period.CHEIAS: Decimal(1),
    }
