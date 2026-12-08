"""Shared fixtures. A fixed ``as_of`` date keeps every test deterministic."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.data.repository import InventoryRepository
from app.data.seed import build_dataset
from app.main import create_app
from app.models.schemas import RiskLevel, StockForecast
from app.services.analytics import AnalysisResult, run_analysis

AS_OF = date(2026, 1, 15)


@pytest.fixture
def settings() -> Settings:
    return Settings(groq_api_key=None)


@pytest.fixture
def repo() -> InventoryRepository:
    return InventoryRepository(build_dataset(as_of=AS_OF))


@pytest.fixture
def result(repo: InventoryRepository, settings: Settings) -> AnalysisResult:
    return run_analysis(repo, settings)


@pytest.fixture
def client(repo: InventoryRepository, settings: Settings) -> TestClient:
    return TestClient(create_app(settings=settings, repo=repo))


def make_forecast(
    facility_id: str = "FAC-A",
    medicine_id: str = "MED-AMX",
    *,
    usable: int = 10,
    demand: float = 2.0,
    days: int | None = 5,
    risk: RiskLevel = RiskLevel.CRITICAL,
    std: float = 0.5,
    horizon: int = 60,
) -> StockForecast:
    """Build a StockForecast with constant demand for unit tests."""
    return StockForecast(
        facility_id=facility_id,
        medicine_id=medicine_id,
        current_stock=usable,
        usable_stock=usable,
        avg_daily_demand=demand,
        demand_std=std,
        trend_pct=0.0,
        forecast_daily=[demand] * horizon,
        history_daily=[round(demand)] * 90,
        projected_stock=[],
        days_to_stockout=days,
        stockout_date=None,
        risk_level=risk,
        risk_score=50,
    )
