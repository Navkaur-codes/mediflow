"""REST API. All inputs are validated; all outputs are typed Pydantic models."""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from app.api.rate_limit import RateLimiter, client_ip
from app.config import Settings
from app.data.repository import InventoryRepository, TransferStateError
from app.data.scenario import PRESETS
from app.models.schemas import (
    AssistantAnswer,
    AssistantQuery,
    AuditEntry,
    DashboardSummary,
    ExpiryRisk,
    Facility,
    ForecastAccuracy,
    Insight,
    Medicine,
    PurchaseRecommendation,
    RiskLevel,
    Scenario,
    ScenarioPreset,
    ScenarioResult,
    StockForecast,
    TransferDecision,
    TransferExecution,
    TransferProposal,
    TransferStatus,
    VerificationReport,
)
from app.services.analytics import AnalyticsEngine, summarise
from app.services.assistant import FactSheet, SupplyAssistant
from app.services.scenarios import compare
from app.services.verification import run_verification

router = APIRouter(prefix="/api", tags=["supply-intelligence"])

FacilityId = Annotated[str | None, Query(pattern=r"^FAC-[A-Z]$", description="e.g. FAC-A")]
TransferId = Annotated[str, Path(pattern=r"^TR-[A-Z]{3}-[A-Z]{2}$", description="e.g. TR-AMX-BA")]


# ------------------------------------------------------------- dependencies
def get_engine(request: Request) -> AnalyticsEngine:
    return request.app.state.engine


def get_repo(request: Request) -> InventoryRepository:
    return request.app.state.repo


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def get_assistant(request: Request) -> SupplyAssistant:
    return request.app.state.assistant


Engine = Annotated[AnalyticsEngine, Depends(get_engine)]
Repo = Annotated[InventoryRepository, Depends(get_repo)]
AppSettings = Annotated[Settings, Depends(get_settings_dep)]


def _limit(request: Request, limiter: RateLimiter, settings: Settings) -> None:
    if not limiter.allow(client_ip(request, settings.trust_proxy_headers)):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests; try again soon")


def require_approver(request: Request, settings: AppSettings) -> None:
    """Authorised personnel only: constant-time bearer-token check when APPROVER_TOKEN is set."""
    expected = settings.approver_token
    if expected is None:
        return  # open demo mode, reported by /api/health and recorded in the audit trail
    scheme, _, supplied = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Approver token required",
            headers={"WWW-Authenticate": "Bearer"},
        )


Approver = Annotated[None, Depends(require_approver)]


def _ensure_facility(engine: AnalyticsEngine, facility_id: str | None) -> None:
    if facility_id and engine.repo.facility(facility_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown facility")


def _open_transfer(engine: AnalyticsEngine, transfer_id: str) -> TransferProposal:
    proposal = next((t for t in engine.result().transfers if t.id == transfer_id), None)
    if proposal is None:
        if engine.repo.transfer_status(transfer_id) is TransferStatus.EXECUTED:
            raise HTTPException(status.HTTP_409_CONFLICT, "Transfer already executed")
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown transfer")
    return proposal


def _actor(name: str, settings: Settings) -> str:
    return name if settings.approver_token else f"{name} (demo mode)"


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
    backtest_wape: float | None = None


class Health(BaseModel):
    status: str
    llm_enabled: bool
    llm_model: str | None
    approvals_protected: bool
    horizon_days: int


# --------------------------------------------------------------- endpoints
@router.get("/health", response_model=Health)
def health(
    assistant: Annotated[SupplyAssistant, Depends(get_assistant)], settings: AppSettings, engine: Engine
) -> Health:
    return Health(
        status="ok",
        llm_enabled=assistant.llm_enabled,
        llm_model=settings.groq_model if assistant.llm_enabled else None,
        approvals_protected=settings.approver_token is not None,
        horizon_days=len(next(iter(engine.result().forecasts.values())).forecast_daily),
    )


@router.get("/facilities", response_model=list[Facility])
def facilities(engine: Engine) -> list[Facility]:
    return engine.repo.facilities()


@router.get("/medicines", response_model=list[Medicine])
def medicines(engine: Engine) -> list[Medicine]:
    return engine.repo.medicines()


@router.get("/dashboard", response_model=DashboardSummary)
def dashboard(engine: Engine, facility_id: FacilityId = None) -> DashboardSummary:
    _ensure_facility(engine, facility_id)
    repo = engine.repo
    return summarise(engine.result(), len(repo.facilities()), len(repo.medicines()), facility_id)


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


@router.get("/forecast-accuracy", response_model=ForecastAccuracy)
def forecast_accuracy(engine: Engine) -> ForecastAccuracy:
    """Out-of-sample back-test of the demand model against a naive benchmark."""
    accuracy = engine.result().accuracy
    if accuracy is None:  # pragma: no cover - the simulated network always has 90 days of history
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not enough history to back-test")
    return accuracy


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
def redistribution(
    engine: Engine,
    facility_id: FacilityId = None,
    transfer_status: Annotated[TransferStatus | None, Query(alias="status")] = None,
) -> list[TransferProposal]:
    """Open proposals with their decision status, followed by executed transfers."""
    _ensure_facility(engine, facility_id)
    result = engine.result()
    return [
        t
        for t in [*result.transfers, *result.executed]
        if (facility_id is None or facility_id in (t.from_facility_id, t.to_facility_id))
        and (transfer_status is None or t.status is transfer_status)
    ]


@router.post("/transfers/{transfer_id}/decision", response_model=TransferProposal)
def decide_transfer(
    engine: Engine,
    repo: Repo,
    settings: AppSettings,
    _: Approver,
    decision: TransferDecision,
    transfer_id: TransferId,
) -> TransferProposal:
    """Human-in-the-loop approval or rejection by authorised personnel (audited)."""
    proposal = _open_transfer(engine, transfer_id)
    repo.record_decision(proposal, decision.approve, _actor(decision.approver, settings), decision.note)
    new_status = TransferStatus.APPROVED if decision.approve else TransferStatus.REJECTED
    return proposal.model_copy(update={"status": new_status})


@router.post("/transfers/{transfer_id}/execute", response_model=TransferProposal)
def execute_transfer(
    engine: Engine,
    repo: Repo,
    settings: AppSettings,
    _: Approver,
    body: TransferExecution,
    transfer_id: TransferId,
) -> TransferProposal:
    """Dispatch an APPROVED transfer: moves the batches once (idempotent, audited)."""
    proposal = _open_transfer(engine, transfer_id)
    try:
        return repo.execute_transfer(proposal, _actor(body.approver, settings), body.note)
    except TransferStateError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.get("/transfers/{transfer_id}/dispatch-note", response_class=PlainTextResponse)
def dispatch_note(engine: Engine, transfer_id: TransferId) -> str:
    """Printable dispatch note listing each batch, quantity and expiry date."""
    result = engine.result()
    transfer = next((t for t in [*result.transfers, *result.executed] if t.id == transfer_id), None)
    if transfer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown transfer")
    if transfer.status not in (TransferStatus.APPROVED, TransferStatus.EXECUTED):
        raise HTTPException(status.HTTP_409_CONFLICT, "Dispatch notes are issued only for approved transfers")
    repo = engine.repo
    medicine, src, dst = (
        repo.medicine(transfer.medicine_id),
        repo.facility(transfer.from_facility_id),
        repo.facility(transfer.to_facility_id),
    )
    lines = [
        f"MediFlow dispatch note {transfer.id} ({transfer.status.value})",
        f"Medicine: {medicine.name if medicine else transfer.medicine_id}",
        f"From: {src.name if src else transfer.from_facility_id}",
        f"To:   {dst.name if dst else transfer.to_facility_id}",
        f"Road distance: {transfer.distance_km:.0f} km, transit ~{transfer.travel_days} day(s)",
        "",
        "Batch, Quantity, Expiry",
        *(f"{a.batch_id}, {a.quantity}, {a.expiry_date.isoformat()}" for a in transfer.allocations),
        f"Total: {transfer.quantity}",
    ]
    return "\n".join(lines) + "\n"


@router.get("/audit", response_model=list[AuditEntry])
def audit(repo: Repo, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[AuditEntry]:
    """Every approval, rejection and execution, newest first."""
    return repo.audit_log()[:limit]


@router.get("/procurement", response_model=list[PurchaseRecommendation])
def procurement(engine: Engine, facility_id: FacilityId = None) -> list[PurchaseRecommendation]:
    _ensure_facility(engine, facility_id)
    return [p for p in engine.result().procurement if facility_id is None or p.facility_id == facility_id]


@router.get("/insights", response_model=list[Insight])
def insights(
    engine: Engine, facility_id: FacilityId = None, limit: Annotated[int, Query(ge=1, le=100)] = 50
) -> list[Insight]:
    _ensure_facility(engine, facility_id)
    rows = [
        i for i in engine.result().insights if facility_id is None or facility_id in i.affected_facilities
    ]
    return rows[:limit]


@router.get("/scenarios", response_model=list[ScenarioPreset])
def scenario_presets() -> list[ScenarioPreset]:
    return list(PRESETS)


@router.post("/scenario", response_model=ScenarioResult)
def run_scenario(
    scenario: Scenario, request: Request, engine: Engine, settings: AppSettings
) -> ScenarioResult:
    """What-if stress test (demand surge, supplier delay, shorter shelf life). Never changes live data."""
    _limit(request, request.app.state.scenario_limiter, settings)
    repo = engine.repo
    return compare(
        scenario,
        engine.result(),
        engine.scenario_result(scenario),
        len(repo.facilities()),
        len(repo.medicines()),
    )


@router.get("/verify", response_model=VerificationReport)
def verify(request: Request, engine: Engine, settings: AppSettings) -> VerificationReport:
    """Run the platform's safety and accuracy checks against the live data."""
    _limit(request, request.app.state.scenario_limiter, settings)
    return run_verification(engine.result(), engine.repo, settings)


@router.post("/assistant", response_model=AssistantAnswer)
def assistant(
    query: AssistantQuery,
    request: Request,
    engine: Engine,
    settings: AppSettings,
    bot: Annotated[SupplyAssistant, Depends(get_assistant)],
) -> AssistantAnswer:
    _limit(request, request.app.state.limiter, settings)
    facility_id = query.facility_id or None
    _ensure_facility(engine, facility_id)
    return bot.answer(query.question, FactSheet(engine.result(), engine.repo, facility_id))
