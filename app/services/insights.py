"""AI decision intelligence: turn model outputs into explained, actionable insights.

Each insight answers the three questions the challenge asks for:
*why* a shortage (or wastage) will happen, *which facilities* are affected and
*which supply-chain action* reduces the risk. Rejected transfers are never
recommended. O(P log P + E) for P risky pairs and E expiry risks.
"""

from __future__ import annotations

from collections import defaultdict

from app.constants import HIGH_VALUE_WASTAGE_INR, RISING_TREND_PCT
from app.models.schemas import (
    ExpiryAction,
    ExpiryRisk,
    Facility,
    Insight,
    Medicine,
    PurchaseRecommendation,
    RiskLevel,
    StockForecast,
    TransferProposal,
    TransferStatus,
)
from app.services.risk import severity_rank

_VERB = {TransferStatus.PENDING_APPROVAL: "Approve", TransferStatus.APPROVED: "Execute approved"}


def _money(value: float) -> str:
    return f"₹{value:,.0f}"


def shortage_reasons(forecast: StockForecast, medicine: Medicine) -> list[str]:
    """Plain-language causes of a predicted shortage. O(1)."""
    reasons = []
    days = forecast.days_to_stockout
    reasons.append(
        f"Usable stock of {forecast.usable_stock} {medicine.unit}s covers about {days} days "
        f"at ~{forecast.avg_daily_demand:.1f}/day, but a new order takes "
        f"{medicine.lead_time_days} days to arrive."
    )
    if forecast.trend_pct >= RISING_TREND_PCT:
        reasons.append(f"Consumption rose {forecast.trend_pct:.0f}% over the last 4 weeks.")
    if forecast.current_stock > forecast.usable_stock:
        reasons.append(
            f"{forecast.current_stock - forecast.usable_stock} units on the shelf will expire "
            "before they can be dispensed."
        )
    if medicine.is_critical:
        reasons.append("Critical essential medicine: a stockout directly interrupts patient care.")
    return reasons


def _shortage_insight(
    forecast: StockForecast,
    medicine: Medicine,
    facilities: dict[str, Facility],
    inbound: list[TransferProposal],
    purchase: PurchaseRecommendation | None,
) -> Insight:
    facility = facilities[forecast.facility_id]
    actions = [
        f"{_VERB[t.status]} transfer {t.id}: {t.quantity} {medicine.unit}s from "
        f"{facilities[t.from_facility_id].name} ({t.distance_km:.0f} km, ~{t.travel_days} day)."
        for t in inbound
    ]
    if purchase:
        actions.append(
            f"Raise purchase order for {purchase.quantity} {medicine.unit}s by "
            f"{purchase.order_by:%d %b} (≈{_money(purchase.estimated_cost)})."
        )
    if not inbound:
        actions.insert(
            0,
            "No facility within transport range has surplus: expedite procurement "
            "or request an emergency supply from the district store.",
        )
    covered_days = sum(t.stockout_days_averted for t in inbound)
    impact = (
        f"Transfers add ~{covered_days} days of cover, bridging the gap until the new order arrives."
        if inbound
        else "Early ordering minimises the number of days without stock."
    )
    return Insight(
        id=f"INS-S-{facility.id[-1]}-{medicine.id[4:]}",
        severity=forecast.risk_level,
        title=f"{medicine.name} may run out at {facility.name} in {forecast.days_to_stockout} days",
        facility_id=facility.id,
        medicine_id=medicine.id,
        reasons=shortage_reasons(forecast, medicine),
        affected_facilities=[facility.id, *(t.from_facility_id for t in inbound)],
        recommended_actions=actions,
        expected_impact=impact,
    )


def _expiry_insight(
    risk: ExpiryRisk, medicine: Medicine, facilities: dict[str, Facility], outbound: list[TransferProposal]
) -> Insight:
    facility = facilities[risk.facility_id]
    moved = [t for t in outbound if risk.batch_id in t.batch_ids]
    actions = [
        f"{_VERB[t.status]} transfer {t.id}: send {t.quantity} {medicine.unit}s to "
        f"{facilities[t.to_facility_id].name}, which needs them now."
        for t in moved
    ] or [
        "Dispense this batch first (FEFO) and alert prescribers.",
        "Offer the batch to nearby facilities or return it to the supplier if allowed.",
    ]
    saved = sum(t.wastage_avoided for t in moved)
    impact = (
        f"Saves {saved} of {risk.projected_wastage} units "
        f"(≈{_money(saved * medicine.unit_cost)}) from being discarded."
        if saved
        else f"Up to {_money(risk.value_at_risk)} of stock can still be saved."
    )
    severity = RiskLevel.HIGH if risk.value_at_risk >= HIGH_VALUE_WASTAGE_INR else RiskLevel.MEDIUM
    return Insight(
        id=f"INS-E-{risk.batch_id}",
        severity=severity,
        title=f"{risk.projected_wastage} {medicine.unit}s of {medicine.name} at "
        f"{facility.name} will expire unused",
        facility_id=facility.id,
        medicine_id=medicine.id,
        reasons=[
            f"Batch {risk.batch_id} ({risk.quantity} units) expires on "
            f"{risk.expiry_date:%d %b %Y}, in {risk.days_to_expiry} days.",
            f"At forecast demand only {risk.quantity - risk.projected_wastage} units will be "
            "dispensed before then.",
        ],
        affected_facilities=[facility.id, *(t.to_facility_id for t in moved)],
        recommended_actions=actions,
        expected_impact=impact,
    )


def build_insights(
    forecasts: dict[tuple[str, str], StockForecast],
    expiry: list[ExpiryRisk],
    transfers: list[TransferProposal],
    purchases: list[PurchaseRecommendation],
    medicines: dict[str, Medicine],
    facilities: dict[str, Facility],
) -> list[Insight]:
    """Ranked, explained insights: shortages first, then avoidable expiry wastage."""
    inbound: dict[tuple[str, str], list[TransferProposal]] = defaultdict(list)
    outbound: dict[tuple[str, str], list[TransferProposal]] = defaultdict(list)
    for t in transfers:
        if t.status not in _VERB:
            continue  # rejected: a human said no, so do not recommend it again
        inbound[(t.to_facility_id, t.medicine_id)].append(t)
        outbound[(t.from_facility_id, t.medicine_id)].append(t)
    purchase_by_key = {(p.facility_id, p.medicine_id): p for p in purchases}

    shortages = sorted(
        (item for item in forecasts.items() if item[1].risk_level in (RiskLevel.CRITICAL, RiskLevel.HIGH)),
        key=lambda item: -item[1].risk_score,
    )
    insights = [
        _shortage_insight(f, medicines[key[1]], facilities, inbound[key], purchase_by_key.get(key))
        for key, f in shortages
    ]
    insights += [
        _expiry_insight(r, medicines[r.medicine_id], facilities, outbound[(r.facility_id, r.medicine_id)])
        for r in expiry
        if r.action is ExpiryAction.REDISTRIBUTE
    ]
    # Stable sort: most severe first, keeping the urgency order built above.
    insights.sort(key=lambda i: severity_rank(i.severity))
    return insights
