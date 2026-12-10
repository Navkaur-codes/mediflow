"""Intelligent procurement planning (continuous-review reorder-point policy).

    safety stock   SS  = z * sigma * sqrt(L)
    reorder point  ROP = d * L + SS
    position       IP  = usable stock + APPROVED incoming - APPROVED outgoing transfers
    order qty      Q   = d * (L + review period) + SS - IP      (when IP <= ROP)

``d`` is the *forecast* mean daily demand over the planning window, so rising
demand trends increase the order automatically. Only transfers that authorised
staff have approved count towards the position: a pending or rejected proposal
never reduces an order. O(P log P) for P facility x medicine pairs.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, timedelta
from statistics import fmean

from app.config import Settings
from app.constants import REORDER_LOOKAHEAD_DAYS, RISING_TREND_PCT
from app.models.schemas import (
    Medicine,
    PurchaseRecommendation,
    RiskLevel,
    StockForecast,
    TransferProposal,
    TransferStatus,
)
from app.services.risk import severity_rank

LOOKAHEAD_DAYS = REORDER_LOOKAHEAD_DAYS


def net_transfers(
    transfers: list[TransferProposal], statuses: tuple[TransferStatus, ...] = (TransferStatus.APPROVED,)
) -> dict[tuple[str, str], int]:
    """Net units per (facility, medicine) for transfers in ``statuses``: positive = incoming. O(T)."""
    net: dict[tuple[str, str], int] = defaultdict(int)
    for t in transfers:
        if t.status not in statuses:
            continue
        net[(t.to_facility_id, t.medicine_id)] += t.quantity
        net[(t.from_facility_id, t.medicine_id)] -= t.quantity
    return net


def plan_purchase(
    forecast: StockForecast,
    medicine: Medicine,
    net_incoming: int,
    settings: Settings,
    as_of: date,
    pending_incoming: int = 0,
) -> PurchaseRecommendation | None:
    """Reorder-point decision for one facility x medicine pair. O(L + R) for the demand window."""
    lead = medicine.lead_time_days
    window = forecast.forecast_daily[: lead + settings.review_period_days] or [0.0]
    demand = fmean(window)
    if demand <= 0:
        return None
    safety_stock = settings.service_level_z * forecast.demand_std * math.sqrt(lead)
    reorder_point = demand * lead + safety_stock
    position = forecast.usable_stock + net_incoming
    days_until_reorder = (position - reorder_point) / demand
    if days_until_reorder > LOOKAHEAD_DAYS:
        return None

    quantity = math.ceil(demand * (lead + settings.review_period_days) + safety_stock - position)
    if quantity <= 0:
        return None
    if position < demand * lead:
        urgency = RiskLevel.CRITICAL
        reason = (
            f"Stock position ({position}) will not last the {lead}-day lead time; "
            "order immediately and bridge with a transfer."
        )
    elif position <= reorder_point:
        urgency = RiskLevel.HIGH
        reason = f"Stock position ({position}) is below the reorder point ({round(reorder_point)})."
    else:
        urgency = RiskLevel.MEDIUM
        reason = (
            f"Reorder point ({round(reorder_point)}) will be reached in "
            f"~{math.ceil(days_until_reorder)} days at forecast demand."
        )
    if forecast.trend_pct >= RISING_TREND_PCT:
        reason += f" Demand is trending up {forecast.trend_pct:.0f}%."
    if pending_incoming > 0:
        reason += (
            f" A proposed transfer of {pending_incoming} units awaits approval; approving it "
            "lowers this order."
        )
    return PurchaseRecommendation(
        facility_id=forecast.facility_id,
        medicine_id=forecast.medicine_id,
        quantity=quantity,
        reorder_point=round(reorder_point),
        inventory_position=position,
        order_by=as_of + timedelta(days=max(0, math.floor(days_until_reorder))),
        estimated_cost=round(quantity * medicine.unit_cost, 2),
        urgency=urgency,
        reason=reason,
    )


def plan_procurement(
    forecasts: dict[tuple[str, str], StockForecast],
    medicines: dict[str, Medicine],
    transfers: list[TransferProposal],
    settings: Settings,
    as_of: date,
) -> list[PurchaseRecommendation]:
    """Purchase plan for every stocked pair, most urgent first."""
    net = net_transfers(transfers)
    pending = net_transfers(transfers, (TransferStatus.PENDING_APPROVAL,))
    plans = [
        plan
        for key, forecast in forecasts.items()
        if (
            plan := plan_purchase(
                forecast, medicines[key[1]], net.get(key, 0), settings, as_of, max(0, pending.get(key, 0))
            )
        )
    ]
    plans.sort(key=lambda p: (severity_rank(p.urgency), p.order_by))
    return plans
