"""Domain and API data models."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class FacilityType(StrEnum):
    DISTRICT_HOSPITAL = "District Hospital"
    CHC = "Community Health Centre"
    PHC = "Primary Health Centre"


class RiskLevel(StrEnum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class ExpiryAction(StrEnum):
    REDISTRIBUTE = "REDISTRIBUTE"
    USE_FIRST = "USE_FIRST"
    MONITOR = "MONITOR"


class TransferStatus(StrEnum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXECUTED = "EXECUTED"


class AuditAction(StrEnum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXECUTED = "EXECUTED"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


# ---------------------------------------------------------------- master data
class Facility(_Frozen):
    id: str
    name: str
    type: FacilityType
    district: str
    latitude: float
    longitude: float
    has_cold_chain: bool


class Medicine(_Frozen):
    id: str
    name: str
    category: str
    unit: str
    unit_cost: float = Field(gt=0)
    lead_time_days: int = Field(gt=0)
    requires_cold_chain: bool = False
    is_critical: bool = False


class Batch(_Frozen):
    id: str
    facility_id: str
    medicine_id: str
    quantity: int = Field(ge=0)
    expiry_date: date


# ------------------------------------------------------------------ analytics
class StockForecast(BaseModel):
    facility_id: str
    medicine_id: str
    current_stock: int
    usable_stock: int
    avg_daily_demand: float
    demand_std: float
    trend_pct: float  # % change in demand, recent 4 weeks vs previous 4 weeks
    forecast_daily: list[float]
    history_daily: list[int]
    projected_stock: list[float]  # closing stock per forecast day (FEFO, expiry-aware)
    days_to_stockout: int | None  # None = no stockout within the horizon
    stockout_date: date | None
    risk_level: RiskLevel
    risk_score: int = Field(ge=0, le=100)
    # Out-of-sample accuracy on the last 14 days of history (None if history is too short).
    backtest_mae: float | None = None
    backtest_wape: float | None = None


class ForecastAccuracy(BaseModel):
    """Network-wide back-test: model versus a naive 4-week-average benchmark."""

    holdout_days: int
    pairs_evaluated: int
    mae: float
    wape_pct: float
    naive_wape_pct: float
    skill_pct: float  # % error reduction versus the naive benchmark (positive = better)


class ExpiryRisk(BaseModel):
    batch_id: str
    facility_id: str
    medicine_id: str
    quantity: int
    expiry_date: date
    days_to_expiry: int
    projected_wastage: int
    value_at_risk: float
    action: ExpiryAction


class BatchAllocation(BaseModel):
    """Units taken from one donor batch (the dispatch note line)."""

    batch_id: str
    quantity: int = Field(gt=0)
    expiry_date: date


class TransferProposal(BaseModel):
    id: str
    medicine_id: str
    from_facility_id: str
    to_facility_id: str
    quantity: int
    batch_ids: list[str]
    allocations: list[BatchAllocation] = Field(default_factory=list)
    distance_km: float
    travel_days: int
    arrives_before_stockout: bool
    wastage_avoided: int
    stockout_days_averted: int
    rationale: str
    status: TransferStatus = TransferStatus.PENDING_APPROVAL


class PurchaseRecommendation(BaseModel):
    facility_id: str
    medicine_id: str
    quantity: int
    reorder_point: int
    inventory_position: int
    order_by: date
    estimated_cost: float
    urgency: RiskLevel
    reason: str


class Insight(BaseModel):
    id: str
    severity: RiskLevel
    title: str
    facility_id: str
    medicine_id: str
    reasons: list[str]
    affected_facilities: list[str]
    recommended_actions: list[str]
    expected_impact: str


class AuditEntry(BaseModel):
    """Immutable record of a human decision on a transfer."""

    id: int
    timestamp: datetime
    action: AuditAction
    transfer_id: str
    actor: str
    note: str | None = None
    quantity: int
    from_facility_id: str
    to_facility_id: str
    medicine_id: str


class DashboardSummary(BaseModel):
    as_of: date
    facilities: int
    medicines: int
    critical_risks: int
    stockouts_within_7_days: int
    expiring_value_30_days: float
    projected_wastage_value: float
    transfers_proposed: int
    transfers_approved: int = 0
    procurement_cost: float


# ------------------------------------------------------------------ requests
_ACTOR_PATTERN = r"^[A-Za-z][A-Za-z .'-]{1,59}$"


class TransferDecision(BaseModel):
    approve: bool
    approver: str = Field(default="Duty pharmacist", pattern=_ACTOR_PATTERN)
    note: str | None = Field(default=None, max_length=200)


class TransferExecution(BaseModel):
    approver: str = Field(default="Duty pharmacist", pattern=_ACTOR_PATTERN)
    note: str | None = Field(default=None, max_length=200)


class Scenario(BaseModel):
    """What-if stress test applied on top of the live data (never mutates it)."""

    model_config = ConfigDict(frozen=True)

    demand_multiplier: float = Field(default=1.0, ge=0.5, le=3.0)
    lead_time_offset_days: int = Field(default=0, ge=0, le=30)
    expiry_compression_days: int = Field(default=0, ge=0, le=60)


class ScenarioPreset(BaseModel):
    id: str
    label: str
    description: str
    scenario: Scenario


class ScenarioRisk(BaseModel):
    facility_id: str
    medicine_id: str
    days_to_stockout: int | None
    risk_level: RiskLevel
    baseline_days_to_stockout: int | None
    baseline_risk_level: RiskLevel


class ScenarioResult(BaseModel):
    scenario: Scenario
    baseline: DashboardSummary
    projected: DashboardSummary
    newly_at_risk: list[ScenarioRisk]
    top_risks: list[ScenarioRisk]


class VerificationCheck(BaseModel):
    name: str
    passed: bool
    detail: str


class VerificationReport(BaseModel):
    passed: bool
    checks: list[VerificationCheck]
    elapsed_ms: float


class AssistantQuery(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    facility_id: str | None = Field(default=None, pattern=r"^FAC-[A-Z]$")


class AssistantAnswer(BaseModel):
    answer: str
    source: str  # "groq" or "rules"
