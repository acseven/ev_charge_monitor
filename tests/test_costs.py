"""Tests for cost rules and receipts."""

from decimal import Decimal

import pytest
from engine.costs import (
    CemeProfile,
    CostRule,
    LineUnit,
    OpcProfile,
    ProrateBy,
    RateLine,
    Receipt,
    ReceiptLine,
    RuleKind,
    TaxProfile,
    estimate_receipt,
    monthly_fee_total,
    prorate_monthly,
    session_cost,
    time_cost_dominates,
    to_cents,
    validate_receipt,
)

D = Decimal


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0.125", "0.13"), ("0.135", "0.14"), ("2.675", "2.68"), ("-0.125", "-0.13"), ("1", "1.00")],
)
def test_to_cents_half_up(value: str, expected: str) -> None:
    assert to_cents(D(value)) == D(expected)


def test_location_rules_combined() -> None:
    rules = [
        CostRule(RuleKind.PER_KWH, D("0.20")),
        CostRule(RuleKind.PER_SESSION, D("1.50")),
        CostRule(RuleKind.PER_MINUTE, D("0.01")),
        CostRule(RuleKind.OTHER, D("0.50"), "Parking"),
        CostRule(RuleKind.PERCENT, D(10), "Management"),
        CostRule(RuleKind.MONTHLY, D(15), "Wallbox subscription"),
    ]
    cost = session_cost(rules, energy_kwh=D(18), duration_min=D(60))
    by_cat = cost.by_category()
    assert by_cat["per_kwh"] == D("3.60")
    assert by_cat["per_session"] == D("1.50")
    assert by_cat["per_minute"] == D("0.60")
    assert by_cat["other"] == D("0.50")
    assert by_cat["percent"] == D("0.62")  # 10 % of 6.20
    assert "monthly" not in by_cat
    assert cost.total == D("6.82")
    assert monthly_fee_total(rules) == D(15)
    assert [line.label for line in cost.lines if line.category == "other"] == ["Parking"]


def test_tariff_energy_line_and_percent_base() -> None:
    cost = session_cost(
        [CostRule(RuleKind.PERCENT, D(5)), CostRule(RuleKind.PERCENT, D(5))],
        energy_kwh=D(10),
        duration_min=D(30),
        tariff_energy_cost=D("2.00"),
    )
    # percents do not compound: 5 % + 5 % of 2.00
    assert cost.total == D("2.20")
    assert cost.lines[0].category == "energy"


def test_monthly_share_kept_apart() -> None:
    cost = session_cost([], energy_kwh=D(1), duration_min=D(1), monthly_share=D(5))
    assert cost.total == 0
    assert cost.total_with_monthly == D(5)


def test_prorate_monthly_by_count_exact_cents() -> None:
    sessions = [("a", D(10)), ("b", D(20)), ("c", D(30))]
    raw = prorate_monthly(D(10), sessions)
    assert abs(sum(raw.values()) - D(10)) < D("1e-20")
    shares = prorate_monthly(D(10), sessions, to_cents_exact=True)
    assert sum(shares.values()) == D("10.00")
    assert sorted(shares.values()) == [D("3.33"), D("3.33"), D("3.34")]


def test_prorate_monthly_by_energy() -> None:
    sessions = [("a", D(10)), ("b", D(30))]
    shares = prorate_monthly(D(20), sessions, by=ProrateBy.ENERGY)
    assert shares == {"a": D(5), "b": D(15)}


def test_prorate_monthly_edge_cases() -> None:
    assert prorate_monthly(D(20), []) == {}
    # all-zero energy falls back to count
    assert prorate_monthly(D(20), [("a", D(0)), ("b", D(0))], by=ProrateBy.ENERGY) == {
        "a": D(10),
        "b": D(10),
    }
    one = prorate_monthly(D("9.999"), [("a", D(1))], to_cents_exact=True)
    assert one == {"a": D("10.00")}


def test_cost_rule_roundtrip() -> None:
    rule = CostRule(RuleKind.PER_MINUTE, D("0.05"), "Idle fee")
    assert CostRule.from_dict(rule.to_dict()) == rule


CEME = CemeProfile(
    "Card A", energy_per_kwh=D("0.12"), tar_per_kwh=D("0.05"), egme_per_session=D("0.20")
)
OPC = OpcProfile("Station 1", per_kwh=D("0.10"), per_minute=D("0.02"), per_activation=D("0.30"))


def test_estimate_receipt_three_parcels() -> None:
    r = estimate_receipt(energy_kwh=D(20), duration_min=D(40), ceme=CEME, opc=OPC)
    assert r.ceme_total == D("3.60")  # 2.40 energy + 1.00 TAR + 0.20 EGME
    assert r.opc_total == D("3.10")  # 2.00 + 0.80 + 0.30
    assert r.iec_total == D("0.020")
    assert r.iva_base == D("6.720")
    assert r.iva_amount == D("1.5456")
    assert r.total == D("8.2656")
    assert to_cents(r.total) == D("8.27")
    parcels = r.parcels()
    assert parcels["taxes"] == D("1.5656")
    assert sum(parcels.values()) == r.total
    assert r.to_breakdown().total == r.total
    assert set(r.to_breakdown().by_category()) == {"ceme", "opc", "taxes"}


def test_receipt_regional_vat_and_zero_opc_lines() -> None:
    opc = OpcProfile("Free station")
    r = estimate_receipt(
        energy_kwh=D(10), duration_min=D(10), ceme=CEME, opc=opc, taxes=TaxProfile(iva_pct=D(18))
    )
    assert r.opc == ()
    assert r.iva_amount == (r.ceme_total + r.iec_total) * D("0.18")


def test_validate_receipt() -> None:
    r = estimate_receipt(energy_kwh=D(20), duration_min=D(40), ceme=CEME, opc=OPC)
    ok = validate_receipt(r, D("8.27"))
    assert ok.matches
    assert ok.difference == 0
    assert ok.parcels == {"ceme": D("3.60"), "opc": D("3.10"), "taxes": D("1.57")}
    issuer_rounding = validate_receipt(r, D("8.26"))
    assert issuer_rounding.matches  # within one cent
    wrong = validate_receipt(r, D("8.40"))
    assert not wrong.matches
    assert wrong.difference == D("0.13")


def test_manual_receipt_with_extra_lines_roundtrip() -> None:
    r = Receipt(
        energy_kwh=D("15.3"),
        duration_min=D(55),
        ceme=(ReceiptLine.fixed("Energy", D("2.10")),),
        opc=(
            RateLine("Time", LineUnit.PER_MINUTE, D("0.025")).bill(D("15.3"), D(55)),
            ReceiptLine.fixed("Idle fee", D("1.00")),
        ),
        iec=ReceiptLine.fixed("IEC", D("0.02")),
        iva_pct=D(23),
    )
    assert r.opc_total == D("2.375")
    restored = Receipt.from_dict(r.to_dict())
    assert restored == r
    assert validate_receipt(restored, to_cents(r.total)).matches


def test_ceme_extra_lines() -> None:
    ceme = CemeProfile(
        "Card B",
        energy_per_kwh=D("0.15"),
        extra=(RateLine("Card fee", LineUnit.PER_SESSION, D("0.10")),),
    )
    r = estimate_receipt(energy_kwh=D(10), duration_min=D(5), ceme=ceme, opc=OPC)
    assert [x.label for x in r.ceme] == ["Energy", "TAR", "Card fee"]
    assert r.ceme_total == D("1.60")


def test_time_cost_dominates() -> None:
    # 50 kW at 0.30 €/kWh = 0.25 €/min of energy
    assert not time_cost_dominates(
        power_kw=D(50), price_per_kwh=D("0.30"), price_per_minute=D("0.10")
    )
    # DC taper to 5 kW: 0.025 €/min of energy < 0.10 €/min of time
    assert time_cost_dominates(power_kw=D(5), price_per_kwh=D("0.30"), price_per_minute=D("0.10"))
    assert not time_cost_dominates(power_kw=D(1), price_per_kwh=D("0.30"), price_per_minute=D(0))
