"""What-if stress tests: rerun the full pipeline on a transformed view and compare.

O(P * (n + H) + B log B) per scenario (one pipeline run); results are cached per
data version and scenario by :class:`app.services.analytics.AnalyticsEngine`.
"""

from __future__ import annotations

from app.models.schemas import RiskLevel, Scenario, ScenarioResult, ScenarioRisk
from app.services.analytics import AnalysisResult, summarise
from app.services.risk import severity_rank

TOP_RISKS = 10
_SHORT = (RiskLevel.CRITICAL, RiskLevel.HIGH)


def compare(
    scenario: Scenario,
    baseline: AnalysisResult,
    projected: AnalysisResult,
    facility_count: int,
    medicine_count: int,
) -> ScenarioResult:
    """Summarise how the scenario changes risk versus today's baseline. O(P log P)."""
    rows = []
    for key, forecast in projected.forecasts.items():
        before = baseline.forecasts[key]
        rows.append(
            ScenarioRisk(
                facility_id=forecast.facility_id,
                medicine_id=forecast.medicine_id,
                days_to_stockout=forecast.days_to_stockout,
                risk_level=forecast.risk_level,
                baseline_days_to_stockout=before.days_to_stockout,
                baseline_risk_level=before.risk_level,
            )
        )
    rows.sort(
        key=lambda r: (
            severity_rank(r.risk_level),
            r.days_to_stockout if r.days_to_stockout is not None else 10**6,
        )
    )
    newly = [r for r in rows if r.risk_level in _SHORT and r.baseline_risk_level not in _SHORT]
    return ScenarioResult(
        scenario=scenario,
        baseline=summarise(baseline, facility_count, medicine_count),
        projected=summarise(projected, facility_count, medicine_count),
        newly_at_risk=newly,
        top_risks=rows[:TOP_RISKS],
    )
