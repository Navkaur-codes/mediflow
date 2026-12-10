"""Analytics engine: runs every model once per data version and caches the result.

Pipeline::

    consumption history --> demand forecast (+ back-test) --> FEFO stock projection
          --> stockout risk + expiry wastage --> redistribution proposals
          --> human decisions applied --> procurement plan (net of APPROVED transfers)
          --> explained insights

Complexity for P facility x medicine pairs, H horizon days, n history days and
B batches: O(P * (n + H) + B log B). The 58-pair demo network runs in ~40 ms;
the result is cached until the repository version changes, so API reads are
dictionary lookups.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import fmean
from threading import Lock

from app.config import Settings
from app.constants import EXPIRY_KPI_DAYS, EXPIRY_WINDOW_DAYS, PLANNING_WINDOW_DAYS, STOCKOUT_ALERT_DAYS
from app.data.repository import RepositoryReader
from app.data.scenario import ScenarioRepository
from app.models.schemas import (
    DashboardSummary,
    ExpiryRisk,
    ForecastAccuracy,
    Insight,
    PurchaseRecommendation,
    RiskLevel,
    Scenario,
    StockForecast,
    TransferProposal,
    TransferStatus,
)
from app.services.expiry import assess_expiry
from app.services.forecasting import BacktestResult, backtest, forecast_demand
from app.services.insights import build_insights
from app.services.procurement import plan_procurement
from app.services.redistribution import RedistributionInput, propose_transfers
from app.services.risk import classify_risk, risk_score
from app.services.simulation import project_stock

_PERCENT = 100
_DECIMALS = 2
_SCENARIO_CACHE_SIZE = 32


@dataclass(frozen=True)
class AnalysisResult:
    as_of: date
    forecasts: dict[tuple[str, str], StockForecast]
    expiry: list[ExpiryRisk]
    transfers: list[TransferProposal]  # open proposals with their current status
    procurement: list[PurchaseRecommendation]
    insights: list[Insight]
    accuracy: ForecastAccuracy | None = None
    executed: list[TransferProposal] = field(default_factory=list)


def effective_horizon(settings: Settings) -> int:
    """Horizon long enough to see every batch in the expiry window expire. O(1)."""
    return max(settings.forecast_horizon_days, EXPIRY_WINDOW_DAYS + 1)


def _analyse_pair(
    repo: RepositoryReader, facility_id: str, medicine_id: str, settings: Settings
) -> tuple[StockForecast, dict[str, int], BacktestResult | None]:
    """Forecast, simulate, score and back-test one facility x medicine pair. O(n + H)."""
    medicine = repo.medicine(medicine_id)
    if medicine is None:  # pragma: no cover - stocked pairs always reference known medicines
        raise KeyError(medicine_id)
    history = repo.consumption(facility_id, medicine_id)
    batches = repo.batches(facility_id, medicine_id)
    demand = forecast_demand(history, repo.as_of, effective_horizon(settings))
    projection = project_stock(batches, demand.daily, repo.as_of)
    test = backtest(history, repo.as_of)

    current = sum(b.quantity for b in batches)
    avg = fmean(demand.daily[:PLANNING_WINDOW_DAYS]) if demand.daily else 0.0
    cv = demand.residual_std / avg if avg > 0 else 0.0
    days = projection.stockout_day
    wape = test.wape_pct if test else None
    forecast = StockForecast(
        facility_id=facility_id,
        medicine_id=medicine_id,
        current_stock=current,
        usable_stock=max(0, current - projection.total_wastage),
        avg_daily_demand=round(avg, 3),
        demand_std=round(demand.residual_std, 3),
        trend_pct=demand.trend_pct,
        forecast_daily=demand.daily,
        history_daily=[round(v) for v in history],
        projected_stock=projection.daily_stock,
        days_to_stockout=days,
        stockout_date=repo.as_of + timedelta(days=days) if days is not None else None,
        risk_level=classify_risk(days, medicine.lead_time_days, settings.safety_days),
        risk_score=risk_score(days, medicine.lead_time_days, settings.safety_days, medicine.is_critical, cv),
        backtest_mae=round(test.mae, 3) if test else None,
        backtest_wape=round(wape, 1) if wape is not None else None,
    )
    return forecast, projection.wastage, test


def summarise_accuracy(tests: list[BacktestResult]) -> ForecastAccuracy | None:
    """Pool per-pair back-tests into one network-wide accuracy figure. O(P)."""
    actual = sum(t.actual_total for t in tests)
    if not tests or actual <= 0:
        return None
    model_error = sum(t.model_abs_error for t in tests)
    naive_error = sum(t.naive_abs_error for t in tests)
    days = sum(t.days for t in tests)
    return ForecastAccuracy(
        holdout_days=tests[0].days,
        pairs_evaluated=len(tests),
        mae=round(model_error / days, 3),
        wape_pct=round(model_error / actual * _PERCENT, 1),
        naive_wape_pct=round(naive_error / actual * _PERCENT, 1),
        skill_pct=round((1 - model_error / naive_error) * _PERCENT, 1) if naive_error else 0.0,
    )


def _with_decisions(repo: RepositoryReader, proposals: list[TransferProposal]) -> list[TransferProposal]:
    """Attach human decisions and drop proposals that were already executed. O(T)."""
    executed = {t.id for t in repo.executed_transfers()}
    return [
        t.model_copy(update={"status": repo.transfer_status(t.id)}) for t in proposals if t.id not in executed
    ]


def run_analysis(repo: RepositoryReader, settings: Settings) -> AnalysisResult:
    """Run the full pipeline once (see module docstring for complexity)."""
    forecasts: dict[tuple[str, str], StockForecast] = {}
    wastage: dict[str, int] = {}
    tests: list[BacktestResult] = []
    for facility_id, medicine_id in repo.stocked_pairs():
        forecast, pair_wastage, test = _analyse_pair(repo, facility_id, medicine_id, settings)
        forecasts[(facility_id, medicine_id)] = forecast
        wastage.update(pair_wastage)
        if test:
            tests.append(test)

    facilities = {f.id: f for f in repo.facilities()}
    medicines = {m.id: m for m in repo.medicines()}
    batches = {key: repo.batches(*key) for key in forecasts}
    all_batches = [b for group in batches.values() for b in group]

    expiry = assess_expiry(all_batches, wastage, medicines, repo.as_of, settings.min_transfer_units)
    proposals = propose_transfers(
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
    transfers = _with_decisions(repo, proposals)
    procurement = plan_procurement(forecasts, medicines, transfers, settings, repo.as_of)
    insights = build_insights(forecasts, expiry, transfers, procurement, medicines, facilities)
    return AnalysisResult(
        as_of=repo.as_of,
        forecasts=forecasts,
        expiry=expiry,
        transfers=transfers,
        procurement=procurement,
        insights=insights,
        accuracy=summarise_accuracy(tests),
        executed=repo.executed_transfers(),
    )


def summarise(
    result: AnalysisResult, facility_count: int, medicine_count: int, facility_id: str | None = None
) -> DashboardSummary:
    """Headline KPIs, optionally scoped to one facility. O(P + E + T)."""

    def in_scope(*ids: str) -> bool:
        return facility_id is None or facility_id in ids

    forecasts = [f for f in result.forecasts.values() if in_scope(f.facility_id)]
    expiry = [r for r in result.expiry if in_scope(r.facility_id)]
    transfers = [t for t in result.transfers if in_scope(t.from_facility_id, t.to_facility_id)]
    open_transfers = [t for t in transfers if t.status is not TransferStatus.REJECTED]
    return DashboardSummary(
        as_of=result.as_of,
        facilities=1 if facility_id else facility_count,
        medicines=medicine_count,
        critical_risks=sum(f.risk_level is RiskLevel.CRITICAL for f in forecasts),
        stockouts_within_7_days=sum(
            f.days_to_stockout is not None and f.days_to_stockout <= STOCKOUT_ALERT_DAYS for f in forecasts
        ),
        expiring_value_30_days=round(
            sum(r.value_at_risk for r in expiry if r.days_to_expiry <= EXPIRY_KPI_DAYS), _DECIMALS
        ),
        projected_wastage_value=round(sum(r.value_at_risk for r in expiry), _DECIMALS),
        transfers_proposed=len(open_transfers),
        transfers_approved=sum(t.status is TransferStatus.APPROVED for t in transfers),
        procurement_cost=round(
            sum(p.estimated_cost for p in result.procurement if in_scope(p.facility_id)), _DECIMALS
        ),
    )


class AnalyticsEngine:
    """Thread-safe cache: analytics are recomputed only when the data version changes."""

    def __init__(self, repo: RepositoryReader, settings: Settings) -> None:
        self._repo = repo
        self._settings = settings
        self._lock = Lock()
        self._cached: tuple[int, AnalysisResult] | None = None
        self._scenarios: dict[Scenario, AnalysisResult] = {}

    @property
    def repo(self) -> RepositoryReader:
        return self._repo

    @property
    def settings(self) -> Settings:
        return self._settings

    def result(self) -> AnalysisResult:
        """Cached analysis for the current data version (recomputed after every write)."""
        with self._lock:
            if self._cached is None or self._cached[0] != self._repo.version:
                self._cached = (self._repo.version, run_analysis(self._repo, self._settings))
                self._scenarios.clear()
            return self._cached[1]

    def scenario_result(self, scenario: Scenario) -> AnalysisResult:
        """Pipeline result under a what-if scenario, cached per data version (bounded LRU)."""
        self.result()  # refresh the version (and clear stale scenarios) first
        with self._lock:
            cached = self._scenarios.pop(scenario, None)
            if cached is None:
                cached = run_analysis(ScenarioRepository(self._repo, scenario), self._settings)
            self._scenarios[scenario] = cached
            while len(self._scenarios) > _SCENARIO_CACHE_SIZE:
                self._scenarios.pop(next(iter(self._scenarios)))
            return cached
