"""Domain and API data models."""

from __future__ import annotations

from datetime import date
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


class TransferProposal(BaseModel):
    id: str
    medicine_id: str
    from_facility_id: str
    to_facility_id: str
    quantity: int
    batch_ids: list[str]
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


class DashboardSummary(BaseModel):
    as_of: date
    facilities: int
    medicines: int
    critical_risks: int
    stockouts_within_7_days: int
    expiring_value_30_days: float
    projected_wastage_value: float
    transfers_proposed: int
    procurement_cost: float


# ------------------------------------------------------------------ requests
class TransferDecision(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=200)


class AssistantQuery(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    facility_id: str | None = Field(default=None, pattern=r"^FAC-[A-Z]$")


class AssistantAnswer(BaseModel):
    answer: str
    source: str  # "groq" or "rules"
