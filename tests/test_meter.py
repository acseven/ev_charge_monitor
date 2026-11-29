"""Tests for meter readings: suggestions, validation, cross-check, summary, TSV and Markdown."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from engine.meter import (
    CheckStatus,
    ExportRow,
    MeterError,
    MeterReading,
    ReadingKind,
    Thresholds,
    clean_kwh,
    cross_check,
    month_summary,
    suggest_end,
    suggest_start,
    to_markdown,
    to_tsv,
    validate,
)

T0 = datetime(2026, 11, 2, 8, 0, tzinfo=UTC)


def reading(value: str, minutes: int = 0, kind=ReadingKind.START, **kw) -> MeterReading:
    return MeterReading("loc", kind, D(value), T0 + timedelta(minutes=minutes), **kw)


def test_suggestions() -> None:
    assert suggest_start(D("4812.6")) == D("4812.6")
    assert suggest_start(None) is None
    assert suggest_end(D("4812.6"), D("7.04")) == D("4819.7")  # rounded up
    assert suggest_end(D("4812.6"), D("7.0")) == D("4819.6")
    assert suggest_end(D("4812.6"), D("7.05"), decimals=0) == D("4820")
    # "Use" on the suggestion never gives meter_below_car.
    assert cross_check(D("4819.7") - D("4812.6"), D("7.04")).ok
    assert suggest_end(None, D("7")) is None


def test_validate_monotonic_and_swap() -> None:
    history = [reading("100.0")]
    assert validate(reading("100.5", 60), history) == []
    with pytest.raises(MeterError) as err:
        validate(reading("99.0", 60), history)
    assert err.value.key == "reading_below_previous"
    assert validate(reading("3.0", 60, meter_swap=True), history) == []
    # A back-dated reading must stay below the next one (insert or edit).
    assert validate(reading("50.0", -60), history) == []
    with pytest.raises(MeterError) as err:
        validate(reading("120.0", -60), history)
    assert err.value.key == "reading_above_next"
    swapped = [reading("3.0", 60, meter_swap=True)]
    assert validate(reading("120.0"), swapped) == []


def test_clean_kwh() -> None:
    assert clean_kwh(D("1007.44"), 1) == D("1007.4")
    assert clean_kwh(D(str(4812.7)), 1) == D("4812.7")
    for bad in ("NaN", "Infinity", "-1", "1e30", "10000000.1"):
        with pytest.raises(MeterError):
            clean_kwh(D(bad), 1)


def test_validate_end_warns_when_inconsistent_with_car() -> None:
    start = reading("100.0", session_id="s1")
    end_ok = reading("107.5", 60, kind=ReadingKind.END, session_id="s1")
    end_bad = reading("120.0", 60, kind=ReadingKind.END, session_id="s1")
    assert validate(end_ok, [start], car_kwh=D(7)) == []
    assert validate(end_bad, [start], car_kwh=D(7)) == ["inconsistent_with_car"]


ONE_STEP = Thresholds(tolerance_kwh=D("0.1"), below_pct=D(0))  # 0 %: one meter step only


@pytest.mark.parametrize(
    ("meter", "car", "thresholds", "status"),
    [
        ("7.5", "7", Thresholds(), CheckStatus.OK),
        ("6.9", "7", Thresholds(below_pct=D(0)), CheckStatus.METER_BELOW_CAR),
        ("9.7", "10", Thresholds(), CheckStatus.OK),  # default: 3 % below allowed
        ("9.6", "10", Thresholds(), CheckStatus.METER_BELOW_CAR),
        ("6.9", "7", ONE_STEP, CheckStatus.OK),  # one meter step
        ("6.8", "7", ONE_STEP, CheckStatus.METER_BELOW_CAR),
        ("8.5", "7", Thresholds(), CheckStatus.PCT_ABOVE),
        ("7.6", "7", Thresholds(abs_kwh=D("0.5")), CheckStatus.ABS_ABOVE),
        ("7.6", "7", Thresholds(pct=D(5)), CheckStatus.PCT_ABOVE),
        ("9.6", "10", Thresholds(below_pct=D(5)), CheckStatus.OK),  # 4 % below, 5 % allowed
        ("9.5", "10", Thresholds(below_pct=D(5)), CheckStatus.OK),  # the limit itself
        ("9.4", "10", Thresholds(below_pct=D(5)), CheckStatus.METER_BELOW_CAR),
        ("9.9", "10", ONE_STEP, CheckStatus.OK),  # 0 %: one step
        ("9.8", "10", ONE_STEP, CheckStatus.METER_BELOW_CAR),
        ("9.8", "10", Thresholds(tolerance_kwh=D("0.3"), below_pct=D(1)), CheckStatus.OK),  # max
        ("12.5", "10", Thresholds(below_pct=D(5)), CheckStatus.PCT_ABOVE),  # above: unchanged
    ],
)
def test_cross_check(meter: str, car: str, thresholds: Thresholds, status: CheckStatus) -> None:
    result = cross_check(D(meter), D(car), thresholds)
    assert result.status is status
    assert result.diff_kwh == D(meter) - D(car)


def test_cross_check_zero_car() -> None:
    assert cross_check(D(0), D(0)).diff_pct is None


H, DAY = timedelta(hours=1), timedelta(days=1)
ROWS = [
    ExportRow("a" * 32, T0, T0 + H, D("7.5"), D("7"), D("7.14"), D("1.2"), "verified"),
    ExportRow("b" * 32, T0 + DAY, None, None, D("5"), None, D("0.8"), "to_complete"),
    ExportRow("c" * 32, T0 + 2 * DAY, T0, D("9"), D("7"), D("28.6"), D("1.44"), "divergent"),
]


def test_month_summary() -> None:
    s = month_summary(ROWS)
    assert s["sessions"] == 3
    assert s["meter_kwh"] == D("16.5")
    assert s["car_kwh"] == D(19)
    assert s["losses_pct"] == (D("16.5") - 14) / 14 * 100  # complete sessions only
    assert s["cost"] == D("3.44")
    assert (s["divergent"], s["to_complete"]) == (1, 1)
    assert month_summary([])["losses_pct"] is None


def test_tsv() -> None:
    lines = to_tsv(ROWS[:2], decimal_sep=",").splitlines()
    assert lines[0].split("\t") == [
        "Session", "Start", "End", "Meter kWh", "Car kWh", "Difference %", "Cost", "Status"
    ]
    assert lines[1].split("\t") == [
        "aaaaaaaa", "2026-11-02 08:00", "2026-11-02 09:00", "7,500", "7,000", "7,1", "1,20",
        "verified",
    ]
    assert lines[2].split("\t")[2:4] == ["", ""]


def test_markdown() -> None:
    lines = to_markdown(ROWS[:1]).splitlines()
    assert lines[0].startswith("| Session | Start |")
    assert lines[1] == "| --- | --- | --- | ---: | ---: | ---: | ---: | --- |"
    assert lines[2] == (
        "| aaaaaaaa | 2026-11-02 08:00 | 2026-11-02 09:00 | 7.500 | 7.000 | 7.1 | 1.20 | verified |"
    )


def test_tsv_pt() -> None:
    lines = to_tsv(ROWS[:2], decimal_sep=",", lang="pt").splitlines()
    assert lines[0].split("\t")[0] == "Sessão"
    assert lines[0].split("\t")[-1] == "Estado"
    assert [line.split("\t")[-1] for line in lines[1:]] == ["Verificada", "Por completar"]


def test_markdown_pt() -> None:
    lines = to_markdown(ROWS[2:], lang="pt-BR").splitlines()
    assert lines[0].startswith("| Sessão | Início | Fim | Contador kWh |")
    assert lines[2].endswith("| Divergente |")
    assert to_markdown(ROWS[2:], lang="de").splitlines()[2].endswith("| divergent |")


def test_reading_round_trip() -> None:
    r = reading("4812.6", note="x", meter_swap=True, source="notification", session_id="s")
    assert MeterReading.from_dict(r.to_dict()) == r


def test_validate_rejects_negative_session_energy() -> None:
    """B2: meter swap allows a lower value, never a negative session delta."""
    start = reading("100.0", session_id="s1")
    end = reading("3.0", 60, kind=ReadingKind.END, session_id="s1", meter_swap=True)
    with pytest.raises(MeterError) as err:
        validate(end, [start])
    assert err.value.key == "negative_session_energy"
    # Edit path: the start moved above an existing (swapped) end.
    swapped_end = reading("101.0", 60, kind=ReadingKind.END, session_id="s1", meter_swap=True)
    with pytest.raises(MeterError) as err:
        validate(reading("102.0", session_id="s1"), [swapped_end])
    assert err.value.key == "negative_session_energy"
