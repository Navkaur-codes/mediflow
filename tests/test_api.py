import pytest
from fastapi.testclient import TestClient

from app.api.rate_limit import RateLimiter
from app.config import Settings
from app.main import create_app


def test_health(client):
    body = client.get("/api/health").json()
    assert body == {
        "status": "ok",
        "llm_enabled": False,
        "llm_model": None,
        "approvals_protected": False,
        "horizon_days": 120,
    }


def test_index_and_security_headers(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "MediFlow" in response.text
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"


def test_api_responses_are_not_cached(client):
    assert client.get("/api/dashboard").headers["Cache-Control"] == "no-store"


def test_dashboard_summary(client):
    body = client.get("/api/dashboard").json()
    assert body["facilities"] == 6 and body["medicines"] == 10
    assert body["critical_risks"] >= 1 and body["transfers_proposed"] >= 1


@pytest.mark.parametrize(
    "path",
    [
        "/api/facilities",
        "/api/medicines",
        "/api/forecasts",
        "/api/expiry",
        "/api/redistribution",
        "/api/procurement",
        "/api/insights",
    ],
)
def test_list_endpoints_return_data(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert isinstance(response.json(), list) and response.json()


def test_forecasts_filter_by_facility_and_risk(client):
    rows = client.get("/api/forecasts", params={"facility_id": "FAC-A", "risk": "CRITICAL"}).json()
    assert rows and all(r["facility_id"] == "FAC-A" and r["risk_level"] == "CRITICAL" for r in rows)
    assert "forecast_daily" not in rows[0]  # list view stays lightweight


def test_forecast_detail_includes_series(client):
    body = client.get("/api/forecasts/FAC-A/MED-AMX").json()
    assert len(body["forecast_daily"]) == len(body["projected_stock"]) == 120
    assert len(body["history_daily"]) == 90


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/api/forecasts?facility_id=FAC-Z", 404),
        ("/api/forecasts?facility_id=<script>", 422),
        ("/api/forecasts/FAC-A/MED-XYZ", 404),
        ("/api/forecasts/FAC-A/bad", 422),
        ("/api/expiry?within_days=0", 422),
        ("/api/insights?limit=1000", 422),
    ],
)
def test_input_validation(client, path, status):
    assert client.get(path).status_code == status


def test_transfer_approval_flow(client):
    transfer = client.get("/api/redistribution", params={"facility_id": "FAC-A"}).json()[0]
    assert transfer["status"] == "PENDING_APPROVAL"
    url = f"/api/transfers/{transfer['id']}/decision"
    assert client.post(url, json={"approve": True}).json()["status"] == "APPROVED"
    listed = {t["id"]: t for t in client.get("/api/redistribution").json()}
    assert listed[transfer["id"]]["status"] == "APPROVED"
    assert client.post(url, json={"approve": False}).json()["status"] == "REJECTED"


def test_unknown_transfer_and_bad_payload(client):
    assert client.post("/api/transfers/TR-AMX-ZZ/decision", json={"approve": True}).status_code == 404
    assert client.post("/api/transfers/TR-AMX-BA/decision", json={}).status_code == 422


def test_assistant_endpoint(client):
    body = client.post(
        "/api/assistant", json={"question": "Which medicines will run out?", "facility_id": "FAC-A"}
    ).json()
    assert body["source"] == "rules" and "Amoxicillin" in body["answer"]


@pytest.mark.parametrize(
    "payload",
    [
        {"question": ""},
        {"question": "x" * 501},
        {"question": "hello", "facility_id": "DROP TABLE"},
    ],
)
def test_assistant_rejects_bad_input(client, payload):
    assert client.post("/api/assistant", json=payload).status_code == 422


def test_assistant_rate_limit(repo):
    client = TestClient(create_app(settings=Settings(assistant_rate_limit_per_minute=2), repo=repo))
    codes = [client.post("/api/assistant", json={"question": "hi there"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_rate_limiter_window_expires():
    limiter = RateLimiter(limit=1, window_seconds=10)
    assert limiter.allow("ip", now=0) and not limiter.allow("ip", now=5)
    assert limiter.allow("ip", now=11)
    assert limiter.allow("other", now=5)


def test_analytics_are_cached_per_version(client):
    engine = client.app.state.engine
    first = engine.result()
    assert engine.result() is first
    engine.repo.version += 1
    assert engine.result() is not first
