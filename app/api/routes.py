"""REST API. All inputs are validated; all outputs are typed Pydantic models."""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from pydantic import BaseModel

from app.api.rate_limit import RateLimiter
from app.models.schemas import (
    AssistantAnswer,
    AssistantQuery,
    DashboardSummary,
    ExpiryRisk,
    Facility,
    Insight,
    Medicine,
    PurchaseRecommendation,
    RiskLevel,
    StockForecast,
    TransferDecision,
    TransferProposal,
    TransferStatus,
)
from app.services.analytics import AnalysisResult, AnalyticsEngine, summarise
from app.services.assistant import FactSheet, SupplyAssistant

router = APIRouter(prefix="/api", tags=["supply-intelligence"])

FacilityId = Annotated[str | None, Query(pattern=r"^FAC-[A-Z]$", description="e.g. FAC-A")]
_ID_PATTERN = r"^[A-Z]{2,4}-[A-Z0-9-]{1,12}$"


# ------------------------------------------------------------- dependencies
def get_engine(request: Request) -> AnalyticsEngine:
    return request.app.state.engine


def get_assistant(request: Request) -> SupplyAssistant:
    return request.app.state.assistant


def get_limiter(request: Request) -> RateLimiter:
    return request.app.state.limiter


Engine = Annotated[AnalyticsEngine, Depends(get_engine)]


def _ensure_facility(engine: AnalyticsEngine, facility_id: str | None) -> None:
    if facility_id and engine.repo.facility(facility_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown facility")


def _with_status(engine: AnalyticsEngine, transfers: list[TransferProposal]) -> list[TransferProposal]:
    repo = engine.repo
    return [t.model_copy(update={"status": repo.transfer_status(t.id)}) for t in transfers]


# ------------------------------------------------------------------ models
class ForecastSummary(BaseModel):
    """Forecast without the daily series (keeps list responses small)."""

    facility_id: str
    medicine_id: str
    current_stock: int
    usable_stock: int
    avg_daily_demand: float
    trend_pct: float
    days_to_stockout: int | None
    risk_level: RiskLevel
    risk_score: int


class Health(BaseModel):
    status: str
    llm_enabled: bool


# --------------------------------------------------------------- endpoints
@router.get("/health", response_model=Health)
def health(assistant: Annotated[SupplyAssistant, Depends(get_assistant)]) -> Health:
    return Health(status="ok", llm_enabled=assistant.llm_enabled)


@router.get("/facilities", response_model=list[Facility])
def facilities(engine: Engine) -> list[Facility]:
    return engine.repo.facilities()


@router.get("/medicines", response_model=list[Medicine])
def medicines(engine: Engine) -> list[Medicine]:
    return engine.repo.medicines()


@router.get("/dashboard", response_model=DashboardSummary)
def dashboard(engine: Engine) -> DashboardSummary:
    repo = engine.repo
    return summarise(engine.result(), len(repo.facilities()), len(repo.medicines()))


@router.get("/forecasts", response_model=list[ForecastSummary])
def forecasts(
    engine: Engine, facility_id: FacilityId = None, risk: Annotated[RiskLevel | None, Query()] = None
) -> list[ForecastSummary]:
    _ensure_facility(engine, facility_id)
    rows = [
        ForecastSummary.model_validate(f, from_attributes=True)
        for f in engine.result().forecasts.values()
        if (facility_id is None or f.facility_id == facility_id) and (risk is None or f.risk_level is risk)
    ]
    rows.sort(key=lambda r: -r.risk_score)
    return rows


@router.get("/forecasts/{facility_id}/{medicine_id}", response_model=StockForecast)
def forecast_detail(
    engine: Engine,
    facility_id: Annotated[str, Path(pattern=r"^FAC-[A-Z]$")],
    medicine_id: Annotated[str, Path(pattern=r"^MED-[A-Z]{3}$")],
) -> StockForecast:
    forecast = engine.result().forecasts.get((facility_id, medicine_id))
    if forecast is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No forecast for this facility/medicine")
    return forecast


@router.get("/expiry", response_model=list[ExpiryRisk])
def expiry(
    engine: Engine, facility_id: FacilityId = None, within_days: Annotated[int, Query(ge=1, le=365)] = 90
) -> list[ExpiryRisk]:
    _ensure_facility(engine, facility_id)
    return [
        r
        for r in engine.result().expiry
        if (facility_id is None or r.facility_id == facility_id)
        and (r.days_to_expiry <= within_days or r.projected_wastage > 0)
    ]


@router.get("/redistribution", response_model=list[TransferProposal])
def redistribution(engine: Engine, facility_id: FacilityId = None) -> list[TransferProposal]:
    _ensure_facility(engine, facility_id)
    transfers = [
        t
        for t in engine.result().transfers
        if facility_id is None or facility_id in (t.from_facility_id, t.to_facility_id)
    ]
    return _with_status(engine, transfers)


@router.post("/transfers/{transfer_id}/decision", response_model=TransferProposal)
def decide_transfer(
    engine: Engine, decision: TransferDecision, transfer_id: Annotated[str, Path(pattern=_ID_PATTERN)]
) -> TransferProposal:
    """Human-in-the-loop approval by authorised personnel."""
    proposal = next((t for t in engine.result().transfers if t.id == transfer_id), None)
    if proposal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown transfer")
    new_status = TransferStatus.APPROVED if decision.approve else TransferStatus.REJECTED
    engine.repo.set_transfer_status(transfer_id, new_status)
    return proposal.model_copy(update={"status": new_status})


@router.get("/procurement", response_model=list[PurchaseRecommendation])
def procurement(engine: Engine, facility_id: FacilityId = None) -> list[PurchaseRecommendation]:
    _ensure_facility(engine, facility_id)
    return [p for p in engine.result().procurement if facility_id is None or p.facility_id == facility_id]


@router.get("/insights", response_model=list[Insight])
def insights(
    engine: Engine, facility_id: FacilityId = None, limit: Annotated[int, Query(ge=1, le=100)] = 50
) -> list[Insight]:
    _ensure_facility(engine, facility_id)
    result: AnalysisResult = engine.result()
    rows = [i for i in result.insights if facility_id is None or facility_id in i.affected_facilities]
    return rows[:limit]


@router.post("/assistant", response_model=AssistantAnswer)
def assistant(
    query: AssistantQuery,
    request: Request,
    engine: Engine,
    bot: Annotated[SupplyAssistant, Depends(get_assistant)],
    limiter: Annotated[RateLimiter, Depends(get_limiter)],
) -> AssistantAnswer:
    client = request.client.host if request.client else "anonymous"
    if not limiter.allow(client):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many questions; try again soon")
    facility_id = query.facility_id or None
    _ensure_facility(engine, facility_id)
    result = engine.result()
    scoped = replace(result, transfers=_with_status(engine, result.transfers))
    return bot.answer(query.question, FactSheet(scoped, engine.repo, facility_id))
