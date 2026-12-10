"""What-if scenarios, live verification, forecast back-testing, horizon and performance."""

from __future__ import annotations

import random
import time
from dataclasses import replace
from datetime import timedelta

import pytest

from app.config import Settings
from app.constants import EXPIRY_WINDOW_DAYS
from app.data.repository import InventoryRepository
from app.data.scenario import PRESETS, ScenarioRepository
from app.data.seed import MEDICINES, Dataset
from app.models.schemas import Batch, Facility, FacilityType, RiskLevel, Scenario
from app.services.analytics import effective_horizon, run_analysis, summarise
from app.services.forecasting import backtest
from app.services.simulation import project_stock
from app.services.verification import run_verification
from tests.conftest import AS_OF


# --------------------------------------------------------------- scenarios
def test_scenario_view_transforms_without_mutating(repo):
    view = ScenarioRepository(
        repo, Scenario(demand_multiplier=2.0, lead_time_offset_days=5, expiry_compression_days=10)
    )
    assert view.medicine("MED-AMX").lead_time_days == repo.medicine("MED-AMX").lead_time_days + 5
    assert view.consumption("FAC-A", "MED-AMX") == [2.0 * v for v in repo.consumption("FAC-A", "MED-AMX")]
    original, shifted = repo.batches("FAC-B", "MED-AMX")[0], view.batches("FAC-B", "MED-AMX")[0]
    assert shifted.expiry_date == original.expiry_date - timedelta(days=10)
    assert view.medicine("MED-NOPE") is None
    baseline = ScenarioRepository(repo, Scenario())
    assert baseline.consumption("FAC-A", "MED-AMX") == repo.consumption("FAC-A", "MED-AMX")
    assert baseline.medicines() == repo.medicines()


def test_scenario_endpoint_compares_with_baseline(client):
    before = client.get("/api/dashboard").json()
    result = client.post("/api/scenario", json={"demand_multiplier": 1.6, "lead_time_offset_days": 7}).json()
    assert result["baseline"] == before
    assert result["projected"]["critical_risks"] > result["baseline"]["critical_risks"]
    assert result["newly_at_risk"] and len(result["top_risks"]) == 10
    assert client.get("/api/dashboard").json() == before  # live data untouched


def test_scenario_results_are_cached(client):
    engine = client.app.state.engine
    scenario = Scenario(demand_multiplier=1.2)
    assert engine.scenario_result(scenario) is engine.scenario_result(scenario)


def test_scenario_presets(client):
    presets = client.get("/api/scenarios").json()
    assert [p["id"] for p in presets] == [p.id for p in PRESETS]
    assert presets[0]["scenario"] == Scenario().model_dump()


@pytest.mark.parametrize(
    "payload",
    [{"demand_multiplier": 10}, {"lead_time_offset_days": -1}, {"expiry_compression_days": 365}],
)
def test_scenario_input_is_bounded(client, payload):
    assert client.post("/api/scenario", json=payload).status_code == 422


def test_scenario_is_rate_limited(repo):
    from fastapi.testclient import TestClient

    from app.main import create_app

    client = TestClient(create_app(settings=Settings(scenario_rate_limit_per_minute=1), repo=repo))
    codes = [client.post("/api/scenario", json={}).status_code for _ in range(2)]
    assert codes == [200, 429]


def test_supplier_delay_raises_risk(repo, settings):
    base = run_analysis(repo, settings)
    delayed = run_analysis(ScenarioRepository(repo, Scenario(lead_time_offset_days=14)), settings)
    assert summarise(delayed, 6, 10).critical_risks > summarise(base, 6, 10).critical_risks


# ------------------------------------------------------------ verification
def test_live_verification_passes(client):
    report = client.get("/api/verify").json()
    failed = [c for c in report["checks"] if not c["passed"]]
    assert report["passed"] and not failed
    assert len(report["checks"]) == 9


def test_verification_still_passes_after_dispatch(client):
    url = "/api/transfers/TR-AMX-BA"
    client.post(f"{url}/decision", json={"approve": True, "approver": "Asha Rao"})
    client.post(f"{url}/execute", json={"approver": "Asha Rao"})
    report = client.get("/api/verify").json()
    assert report["passed"]
    assert "already been moved" in report["checks"][0]["detail"]


def test_verification_detects_rule_violations(repo, result, settings):
    strict = replace(settings, max_transfer_distance_km=10.0)  # proposals were made with 120 km
    checks = {c.name: c for c in run_verification(result, repo, strict).checks}
    assert not checks["Distance and cold-chain limits respected"].passed
    tampered = replace(
        result,
        transfers=[t.model_copy(update={"quantity": 10_000}) for t in result.transfers],
        accuracy=None,
        forecasts={
            k: v.model_copy(update={"risk_level": RiskLevel.LOW}) for k, v in result.forecasts.items()
        },
    )
    checks = {c.name: c for c in run_verification(tampered, repo, settings).checks}
    assert not checks["Donors keep their own safety stock"].passed
    assert not checks["Forecast beats naive benchmark"].passed
    assert not checks["Challenge scenario"].passed


# --------------------------------------------------------------- accuracy
def test_backtest_on_constant_series_is_exact():
    result = backtest([4] * 60, AS_OF)
    assert result.mae == pytest.approx(0) and result.wape_pct == pytest.approx(0)
    assert result.naive_abs_error == pytest.approx(0)


def test_backtest_needs_enough_history():
    assert backtest([1] * 20, AS_OF) is None
    assert backtest([0] * 60, AS_OF).wape_pct is None


def test_model_beats_naive_benchmark(client):
    accuracy = client.get("/api/forecast-accuracy").json()
    assert accuracy["pairs_evaluated"] == 58 and accuracy["holdout_days"] == 14
    assert accuracy["skill_pct"] > 0
    assert accuracy["wape_pct"] < accuracy["naive_wape_pct"]
    assert client.get("/api/forecasts").json()[0]["backtest_wape"] is not None


# ------------------------------------------------------------------ horizon
def test_horizon_covers_the_expiry_window():
    assert effective_horizon(Settings(forecast_horizon_days=30)) == EXPIRY_WINDOW_DAYS + 1
    assert effective_horizon(Settings()) == 120


def test_late_expiring_batch_wastage_is_detected():
    batch = Batch(
        id="late",
        facility_id="FAC-A",
        medicine_id="MED-AMX",
        quantity=100,
        expiry_date=AS_OF + timedelta(days=85),
    )
    projection = project_stock([batch], [0.5] * effective_horizon(Settings()), AS_OF)
    assert projection.wastage == {"late": 58}  # 85 days x 0.5/day dispensed, the rest expires


def test_dashboard_can_be_scoped_to_one_facility(client):
    network = client.get("/api/dashboard").json()
    facility = client.get("/api/dashboard", params={"facility_id": "FAC-A"}).json()
    assert facility["facilities"] == 1
    assert facility["critical_risks"] <= network["critical_risks"]
    assert client.get("/api/dashboard", params={"facility_id": "FAC-Z"}).status_code == 404


# -------------------------------------------------------------- performance
def _synthetic_network(facilities: int, seed: int = 7) -> Dataset:
    rng = random.Random(seed)  # noqa: S311 - test data, not security
    sites = [
        Facility(
            id=f"FAC-{i}",
            name=f"Site {i}",
            type=FacilityType.PHC,
            district="Synthetic",
            latitude=30.5 + rng.random(),
            longitude=75.5 + rng.random(),
            has_cold_chain=True,
        )
        for i in range(facilities)
    ]
    consumption, batches = {}, []
    for site in sites:
        for medicine in MEDICINES:
            rate = rng.uniform(0.5, 4)
            consumption[(site.id, medicine.id)] = [
                max(0, round(rng.gauss(rate, rate * 0.3))) for _ in range(90)
            ]
            for n in range(2):
                batches.append(
                    Batch(
                        id=f"{site.id}-{medicine.id}-{n}",
                        facility_id=site.id,
                        medicine_id=medicine.id,
                        quantity=rng.randint(0, 200),
                        expiry_date=AS_OF + timedelta(days=rng.randint(10, 300)),
                    )
                )
    return Dataset(
        as_of=AS_OF, facilities=sites, medicines=list(MEDICINES), batches=batches, consumption=consumption
    )


def test_pipeline_scales_to_a_500_pair_network(settings):
    repo = InventoryRepository(_synthetic_network(facilities=50))
    started = time.perf_counter()
    result = run_analysis(repo, settings)
    elapsed = time.perf_counter() - started
    assert len(result.forecasts) == 500
    assert elapsed < 3.0, f"500-pair pipeline took {elapsed:.2f}s"
