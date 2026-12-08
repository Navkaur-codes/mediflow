"""Analytics engine: runs every model once per data version and caches the result.

Pipeline::

    consumption history --> demand forecast --> FEFO stock projection
          --> stockout risk + expiry wastage --> redistribution proposals
          --> procurement plan (net of transfers) --> explained insights
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from statistics import fmean
from threading import Lock

from app.config import Settings
from app.data.repository import InventoryRepository
from app.models.schemas import (
    DashboardSummary,
    ExpiryRisk,
    Insight,
    PurchaseRecommendation,
    RiskLevel,
    StockForecast,
    TransferProposal,
)
from app.services.expiry import assess_expiry
from app.services.forecasting import forecast_demand
from app.services.insights import build_insights
from app.services.procurement import plan_procurement
from app.services.redistribution import RedistributionInput, propose_transfers
from app.services.risk import classify_risk, risk_score
from app.services.simulation import project_stock

_PLANNING_WINDOW_DAYS = 30


@dataclass(frozen=True)
class AnalysisResult:
    as_of: date
    forecasts: dict[tuple[str, str], StockForecast]
    expiry: list[ExpiryRisk]
    transfers: list[TransferProposal]
    procurement: list[PurchaseRecommendation]
    insights: list[Insight]


def _analyse_pair(
    repo: InventoryRepository, facility_id: str, medicine_id: str, settings: Settings
) -> tuple[StockForecast, dict[str, int]]:
    medicine = repo.medicine(medicine_id)
    history = repo.consumption(facility_id, medicine_id)
    batches = repo.batches(facility_id, medicine_id)
    demand = forecast_demand(history, repo.as_of, settings.forecast_horizon_days)
    projection = project_stock(batches, demand.daily, repo.as_of)

    current = sum(b.quantity for b in batches)
    avg = fmean(demand.daily[:_PLANNING_WINDOW_DAYS]) if demand.daily else 0.0
    cv = demand.residual_std / avg if avg > 0 else 0.0
    days = projection.stockout_day
    forecast = StockForecast(
        facility_id=facility_id,
        medicine_id=medicine_id,
        current_stock=current,
        usable_stock=max(0, current - projection.total_wastage),
        avg_daily_demand=round(avg, 3),
        demand_std=round(demand.residual_std, 3),
        trend_pct=demand.trend_pct,
        forecast_daily=demand.daily,
        history_daily=history,
        projected_stock=projection.daily_stock,
        days_to_stockout=days,
        stockout_date=repo.as_of + timedelta(days=days) if days is not None else None,
        risk_level=classify_risk(days, medicine.lead_time_days, settings.safety_days),
        risk_score=risk_score(days, medicine.lead_time_days, settings.safety_days, medicine.is_critical, cv),
    )
    return forecast, projection.wastage


def run_analysis(repo: InventoryRepository, settings: Settings) -> AnalysisResult:
    forecasts: dict[tuple[str, str], StockForecast] = {}
    wastage: dict[str, int] = {}
    for facility_id, medicine_id in repo.stocked_pairs():
        forecast, pair_wastage = _analyse_pair(repo, facility_id, medicine_id, settings)
        forecasts[(facility_id, medicine_id)] = forecast
        wastage.update(pair_wastage)

    facilities = {f.id: f for f in repo.facilities()}
    medicines = {m.id: m for m in repo.medicines()}
    batches = {key: repo.batches(*key) for key in forecasts}
    all_batches = [b for group in batches.values() for b in group]

    expiry = assess_expiry(all_batches, wastage, medicines, repo.as_of, settings.min_transfer_units)
    transfers = propose_transfers(
        RedistributionInput(
            facilities=facilities,
            medicines=medicines,
            forecasts=forecasts,
            batches=batches,
            wastage=wastage,
            as_of=repo.as_of,
        ),
        settings,
    )
    procurement = plan_procurement(forecasts, medicines, transfers, settings, repo.as_of)
    insights = build_insights(forecasts, expiry, transfers, procurement, medicines, facilities)
    return AnalysisResult(
        as_of=repo.as_of,
        forecasts=forecasts,
        expiry=expiry,
        transfers=transfers,
        procurement=procurement,
        insights=insights,
    )


def summarise(result: AnalysisResult, facility_count: int, medicine_count: int) -> DashboardSummary:
    return DashboardSummary(
        as_of=result.as_of,
        facilities=facility_count,
        medicines=medicine_count,
        critical_risks=sum(f.risk_level is RiskLevel.CRITICAL for f in result.forecasts.values()),
        stockouts_within_7_days=sum(
            f.days_to_stockout is not None and f.days_to_stockout <= 7 for f in result.forecasts.values()
        ),
        expiring_value_30_days=round(
            sum(r.value_at_risk for r in result.expiry if r.days_to_expiry <= 30), 2
        ),
        projected_wastage_value=round(sum(r.value_at_risk for r in result.expiry), 2),
        transfers_proposed=len(result.transfers),
        procurement_cost=round(sum(p.estimated_cost for p in result.procurement), 2),
    )


class AnalyticsEngine:
    """Thread-safe cache: analytics are recomputed only when the data version changes."""

    def __init__(self, repo: InventoryRepository, settings: Settings) -> None:
        self._repo = repo
        self._settings = settings
        self._lock = Lock()
        self._cached: tuple[int, AnalysisResult] | None = None

    @property
    def repo(self) -> InventoryRepository:
        return self._repo

    def result(self) -> AnalysisResult:
        with self._lock:
            if self._cached is None or self._cached[0] != self._repo.version:
                self._cached = (self._repo.version, run_analysis(self._repo, self._settings))
            return self._cached[1]
