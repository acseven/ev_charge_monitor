"""Session costs: location cost rules and public-charging receipts (CEME / OPC / taxes).

Money is ``Decimal`` and never rounded during computation; use ``to_cents`` (half-up) only when
presenting a value. Currency is not handled here (the HA layer uses ``hass.config.currency``).

Location cost rules (combinable, e.g. home charging billed by a third party):
- ``per_kwh``      amount × kWh
- ``per_session``  flat fee per session
- ``per_minute``   amount × session minutes
- ``monthly``      subscription/management fee: NOT in the session total; reported separately and
                   pro-rated over the month's sessions with ``prorate_monthly``
- ``percent``      commission in % of the sum of the other (non-monthly) lines
- ``other``        fixed amount with a description

Public charging receipt (Mobi.E / ERSE structure, one invoice per charge):
1. CEME (electricity supplier): energy €/kWh + network access tariffs TAR €/kWh + EGME €/session
2. OPC (charge point operator): €/kWh, €/min, €/activation, other lines
3. Taxes: IEC €/kWh (electricity excise) + IVA % applied to CEME + OPC + IEC
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Any

from .models import CostBreakdown, CostLine

CENT = Decimal("0.01")
ZERO = Decimal(0)


def to_cents(amount: Decimal) -> Decimal:
    """Round to cents, half-up (presentation only)."""
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


# ====================================================================== location rules
class RuleKind(StrEnum):
    """Kinds of location cost rules."""

    PER_KWH = "per_kwh"
    PER_SESSION = "per_session"
    PER_MINUTE = "per_minute"
    MONTHLY = "monthly"
    PERCENT = "percent"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class CostRule:
    """One cost rule of a location."""

    kind: RuleKind
    amount: Decimal
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize."""
        return {
            "kind": self.kind.value,
            "amount": str(self.amount),
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CostRule:
        """Deserialize."""
        return cls(
            kind=RuleKind(data["kind"]),
            amount=Decimal(str(data["amount"])),
            description=data.get("description", ""),
        )


_RULE_LABELS = {
    RuleKind.PER_KWH: "Energy",
    RuleKind.PER_SESSION: "Session fee",
    RuleKind.PER_MINUTE: "Time",
    RuleKind.PERCENT: "Commission",
    RuleKind.OTHER: "Other",
}


def session_cost(
    rules: Iterable[CostRule],
    *,
    energy_kwh: Decimal,
    duration_min: Decimal,
    tariff_energy_cost: Decimal | None = None,
    monthly_share: Decimal = ZERO,
) -> CostBreakdown:
    """Cost of one session at a location.

    ``tariff_energy_cost`` is the energy cost from the location's tariff (e.g. from
    ``tariffs.cost_by_period``), added as an ``energy`` line. Percent rules apply to the sum of
    all non-percent lines (not compounding each other).
    """
    rules = list(rules)
    lines: list[CostLine] = []
    if tariff_energy_cost is not None:
        lines.append(CostLine("energy", "Tariff energy", tariff_energy_cost))
    for rule in rules:
        label = rule.description or _RULE_LABELS.get(rule.kind, rule.kind.value)
        match rule.kind:
            case RuleKind.PER_KWH:
                lines.append(CostLine(rule.kind.value, label, rule.amount * energy_kwh))
            case RuleKind.PER_SESSION | RuleKind.OTHER:
                lines.append(CostLine(rule.kind.value, label, rule.amount))
            case RuleKind.PER_MINUTE:
                lines.append(CostLine(rule.kind.value, label, rule.amount * duration_min))
            case RuleKind.PERCENT | RuleKind.MONTHLY:
                pass
    base = sum((line.amount for line in lines), ZERO)
    lines.extend(
        CostLine(
            RuleKind.PERCENT.value,
            rule.description or _RULE_LABELS[RuleKind.PERCENT],
            base * rule.amount / 100,
        )
        for rule in rules
        if rule.kind is RuleKind.PERCENT
    )
    return CostBreakdown(lines=tuple(lines), monthly_share=monthly_share)


def monthly_fee_total(rules: Iterable[CostRule]) -> Decimal:
    """Sum of the monthly fees of a location."""
    return sum((r.amount for r in rules if r.kind is RuleKind.MONTHLY), ZERO)


class ProrateBy(StrEnum):
    """How monthly fees are spread over sessions."""

    COUNT = "count"
    ENERGY = "energy"


def prorate_monthly(
    fee: Decimal,
    sessions: Sequence[tuple[str, Decimal]],
    *,
    by: ProrateBy = ProrateBy.COUNT,
    to_cents_exact: bool = False,
) -> dict[str, Decimal]:
    """Spread a monthly fee over the month's sessions ``[(session_id, kwh), ...]``.

    ``by=ENERGY`` weights by kWh (falls back to COUNT if all are zero). With
    ``to_cents_exact`` the shares are rounded to cents with the largest-remainder method so they
    add up exactly to ``to_cents(fee)``; otherwise shares are unrounded. No sessions -> ``{}``
    (the fee is then shown on its own).
    """
    if not sessions:
        return {}
    weights = [kwh if by is ProrateBy.ENERGY else Decimal(1) for _, kwh in sessions]
    total_w = sum(weights, ZERO)
    if total_w <= 0:
        weights = [Decimal(1)] * len(sessions)
        total_w = Decimal(len(sessions))
    raw = [fee * w / total_w for w in weights]
    if not to_cents_exact:
        return {sid: share for (sid, _), share in zip(sessions, raw, strict=True)}
    target = to_cents(fee)
    floors = [(r / CENT).to_integral_value(rounding=ROUND_FLOOR) * CENT for r in raw]
    leftover = int((target - sum(floors, ZERO)) / CENT)
    order = sorted(range(len(raw)), key=lambda i: (raw[i] - floors[i], -i), reverse=True)
    for i in order[:leftover]:
        floors[i] += CENT
    return {sid: share for (sid, _), share in zip(sessions, floors, strict=True)}


# ====================================================================== receipts
class LineUnit(StrEnum):
    """Unit of a receipt rate."""

    PER_KWH = "per_kwh"
    PER_MINUTE = "per_minute"
    PER_SESSION = "per_session"
    FIXED = "fixed"


@dataclass(frozen=True, slots=True)
class RateLine:
    """A priced item of a CEME/OPC profile."""

    label: str
    unit: LineUnit
    rate: Decimal

    def quantity(self, energy_kwh: Decimal, minutes: Decimal) -> Decimal:
        """Quantity this line applies to."""
        match self.unit:
            case LineUnit.PER_KWH:
                return energy_kwh
            case LineUnit.PER_MINUTE:
                return minutes
            case LineUnit.PER_SESSION | LineUnit.FIXED:
                return Decimal(1)

    def bill(self, energy_kwh: Decimal, minutes: Decimal) -> ReceiptLine:
        """Turn the rate into a receipt line."""
        qty = self.quantity(energy_kwh, minutes)
        return ReceiptLine(self.label, self.unit, self.rate, qty, self.rate * qty)


@dataclass(frozen=True, slots=True)
class ReceiptLine:
    """One line of a receipt (rate × quantity = amount)."""

    label: str
    unit: LineUnit
    rate: Decimal
    quantity: Decimal
    amount: Decimal

    @classmethod
    def fixed(cls, label: str, amount: Decimal) -> ReceiptLine:
        """A line entered as a plain amount."""
        return cls(label, LineUnit.FIXED, amount, Decimal(1), amount)

    def to_dict(self) -> dict[str, Any]:
        """Serialize."""
        return {
            "label": self.label,
            "unit": self.unit.value,
            "rate": str(self.rate),
            "quantity": str(self.quantity),
            "amount": str(self.amount),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ReceiptLine:
        """Deserialize."""
        return cls(
            label=data["label"],
            unit=LineUnit(data["unit"]),
            rate=Decimal(data["rate"]),
            quantity=Decimal(data["quantity"]),
            amount=Decimal(data["amount"]),
        )


@dataclass(frozen=True, slots=True)
class CemeProfile:
    """Electricity supplier for mobility (CEME) prices, e.g. a charging card contract."""

    name: str
    energy_per_kwh: Decimal
    tar_per_kwh: Decimal = ZERO
    egme_per_session: Decimal = ZERO
    extra: tuple[RateLine, ...] = ()
    updated: date | None = None

    def rate_lines(self) -> list[RateLine]:
        """Rates as receipt lines."""
        lines = [
            RateLine("Energy", LineUnit.PER_KWH, self.energy_per_kwh),
            RateLine("TAR", LineUnit.PER_KWH, self.tar_per_kwh),
        ]
        if self.egme_per_session:
            lines.append(RateLine("EGME", LineUnit.PER_SESSION, self.egme_per_session))
        return [*lines, *self.extra]


@dataclass(frozen=True, slots=True)
class OpcProfile:
    """Charge point operator (OPC) prices of a station."""

    name: str
    per_kwh: Decimal = ZERO
    per_minute: Decimal = ZERO
    per_activation: Decimal = ZERO
    extra: tuple[RateLine, ...] = ()

    def rate_lines(self) -> list[RateLine]:
        """Rates as receipt lines (zero rates omitted)."""
        lines = [
            RateLine("Energy", LineUnit.PER_KWH, self.per_kwh),
            RateLine("Time", LineUnit.PER_MINUTE, self.per_minute),
            RateLine("Activation", LineUnit.PER_SESSION, self.per_activation),
        ]
        return [line for line in lines if line.rate] + list(self.extra)


@dataclass(frozen=True, slots=True)
class TaxProfile:
    """Taxes: IEC (€/kWh) and IVA (%). Defaults: Portugal mainland (IVA 23 %).

    IEC default 0.001 €/kWh (1 €/MWh) is an assumption to verify against the current law.
    Madeira IVA 22 %, Azores 18 %.
    """

    iec_per_kwh: Decimal = Decimal("0.001")
    iva_pct: Decimal = Decimal(23)


@dataclass(frozen=True, slots=True)
class Receipt:
    """A public charging receipt in three parcels."""

    energy_kwh: Decimal
    duration_min: Decimal
    ceme: tuple[ReceiptLine, ...] = ()
    opc: tuple[ReceiptLine, ...] = ()
    iec: ReceiptLine | None = None
    iva_pct: Decimal = Decimal(23)
    ceme_name: str = ""
    opc_name: str = ""

    @property
    def ceme_total(self) -> Decimal:
        """CEME parcel (before taxes)."""
        return sum((x.amount for x in self.ceme), ZERO)

    @property
    def opc_total(self) -> Decimal:
        """OPC parcel (before taxes)."""
        return sum((x.amount for x in self.opc), ZERO)

    @property
    def iec_total(self) -> Decimal:
        """Electricity excise duty."""
        return ZERO if self.iec is None else self.iec.amount

    @property
    def iva_base(self) -> Decimal:
        """IVA base: CEME + OPC + IEC."""
        return self.ceme_total + self.opc_total + self.iec_total

    @property
    def iva_amount(self) -> Decimal:
        """IVA."""
        return self.iva_base * self.iva_pct / 100

    @property
    def taxes_total(self) -> Decimal:
        """Taxes parcel: IEC + IVA."""
        return self.iec_total + self.iva_amount

    @property
    def total(self) -> Decimal:
        """Receipt total (unrounded)."""
        return self.iva_base + self.iva_amount

    def parcels(self) -> dict[str, Decimal]:
        """Totals per parcel: ceme / opc / taxes."""
        return {"ceme": self.ceme_total, "opc": self.opc_total, "taxes": self.taxes_total}

    def to_breakdown(self) -> CostBreakdown:
        """As a session cost breakdown (categories ceme/opc/taxes)."""
        lines = [CostLine("ceme", x.label, x.amount) for x in self.ceme]
        lines += [CostLine("opc", x.label, x.amount) for x in self.opc]
        if self.iec is not None:
            lines.append(CostLine("taxes", "IEC", self.iec.amount))
        lines.append(CostLine("taxes", f"IVA {self.iva_pct}%", self.iva_amount))
        return CostBreakdown(lines=tuple(lines))

    def to_dict(self) -> dict[str, Any]:
        """Serialize."""
        return {
            "energy_kwh": str(self.energy_kwh),
            "duration_min": str(self.duration_min),
            "ceme": [x.to_dict() for x in self.ceme],
            "opc": [x.to_dict() for x in self.opc],
            "iec": None if self.iec is None else self.iec.to_dict(),
            "iva_pct": str(self.iva_pct),
            "ceme_name": self.ceme_name,
            "opc_name": self.opc_name,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Receipt:
        """Deserialize."""
        iec = data.get("iec")
        return cls(
            energy_kwh=Decimal(data["energy_kwh"]),
            duration_min=Decimal(data["duration_min"]),
            ceme=tuple(ReceiptLine.from_dict(x) for x in data.get("ceme", [])),
            opc=tuple(ReceiptLine.from_dict(x) for x in data.get("opc", [])),
            iec=None if iec is None else ReceiptLine.from_dict(iec),
            iva_pct=Decimal(data.get("iva_pct", "23")),
            ceme_name=data.get("ceme_name", ""),
            opc_name=data.get("opc_name", ""),
        )


def estimate_receipt(
    *,
    energy_kwh: Decimal,
    duration_min: Decimal,
    ceme: CemeProfile,
    opc: OpcProfile,
    taxes: TaxProfile | None = None,
) -> Receipt:
    """Estimate a receipt from the CEME and OPC profiles (live during a session, or prefill)."""
    taxes = taxes or TaxProfile()
    return Receipt(
        energy_kwh=energy_kwh,
        duration_min=duration_min,
        ceme=tuple(r.bill(energy_kwh, duration_min) for r in ceme.rate_lines()),
        opc=tuple(r.bill(energy_kwh, duration_min) for r in opc.rate_lines()),
        iec=RateLine("IEC", LineUnit.PER_KWH, taxes.iec_per_kwh).bill(energy_kwh, duration_min),
        iva_pct=taxes.iva_pct,
        ceme_name=ceme.name,
        opc_name=opc.name,
    )


@dataclass(frozen=True, slots=True)
class ReceiptValidation:
    """Result of checking a receipt against the total printed on it."""

    computed_total: Decimal  # rounded to cents
    declared_total: Decimal
    difference: Decimal  # declared - computed
    matches: bool
    parcels: dict[str, Decimal] = field(default_factory=dict)  # rounded to cents


def validate_receipt(
    receipt: Receipt, declared_total: Decimal, *, tolerance: Decimal = CENT
) -> ReceiptValidation:
    """Compare the sum of the parcels with the receipt's declared total.

    A tolerance of one cent absorbs per-line rounding done by the issuer.
    """
    computed = to_cents(receipt.total)
    diff = declared_total - computed
    return ReceiptValidation(
        computed_total=computed,
        declared_total=declared_total,
        difference=diff,
        matches=abs(diff) <= tolerance,
        parcels={k: to_cents(v) for k, v in receipt.parcels().items()},
    )


def time_cost_dominates(
    *, power_kw: Decimal, price_per_kwh: Decimal, price_per_minute: Decimal
) -> bool:
    """True when each extra minute costs more in time fees than in energy (DC taper warning)."""
    energy_cost_per_min = power_kw / 60 * price_per_kwh
    return price_per_minute > 0 and price_per_minute > energy_cost_per_min
