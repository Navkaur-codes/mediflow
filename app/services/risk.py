"""Stockout risk scoring.

The core question is: *can normal procurement arrive before the shelf is empty?*
Cover days are therefore compared against the supplier lead time (+ a safety
buffer), then adjusted for clinical criticality and demand volatility.
"""

from __future__ import annotations

from app.models.schemas import RiskLevel

_SEVERITY_ORDER = {RiskLevel.CRITICAL: 0, RiskLevel.HIGH: 1, RiskLevel.MEDIUM: 2, RiskLevel.LOW: 3}
_MEDIUM_COVER_DAYS = 30


def severity_rank(level: RiskLevel) -> int:
    """Sort key: CRITICAL first."""
    return _SEVERITY_ORDER[level]


def classify_risk(days_to_stockout: int | None, lead_time_days: int, safety_days: int) -> RiskLevel:
    if days_to_stockout is None:
        return RiskLevel.LOW
    if days_to_stockout <= lead_time_days:
        return RiskLevel.CRITICAL  # a new order cannot arrive in time
    if days_to_stockout <= lead_time_days + safety_days:
        return RiskLevel.HIGH
    if days_to_stockout <= _MEDIUM_COVER_DAYS:
        return RiskLevel.MEDIUM
    return RiskLevel.LOW


def risk_score(
    days_to_stockout: int | None,
    lead_time_days: int,
    safety_days: int,
    is_critical: bool,
    coefficient_of_variation: float,
) -> int:
    """0-100 score: higher means more urgent."""
    if days_to_stockout is None:
        base = 0.0
    else:
        window = 2 * (lead_time_days + safety_days)
        base = max(0.0, 1 - days_to_stockout / window) * 80
    clinical = 10 if is_critical else 0
    volatility = min(10.0, coefficient_of_variation * 10)
    if days_to_stockout is None:
        clinical = volatility = 0  # no projected stockout -> nothing to amplify
    return round(min(100.0, base + clinical + volatility))
