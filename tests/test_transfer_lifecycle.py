"""Approve -> dispatch -> audit lifecycle, and its effect on procurement and insights."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

AMX_URL = "/api/transfers/TR-AMX-BA"
ASHA = {"approver": "Asha Rao"}


def _order(client: TestClient, facility_id: str = "FAC-A", medicine_id: str = "MED-AMX") -> dict | None:
    rows = client.get("/api/procurement", params={"facility_id": facility_id}).json()
    return next((p for p in rows if p["medicine_id"] == medicine_id), None)


def test_pending_transfer_does_not_reduce_the_order(client):
    order = _order(client)
    forecast = client.get("/api/forecasts/FAC-A/MED-AMX").json()
    assert order["inventory_position"] == forecast["usable_stock"]  # pending units not counted
    assert order["urgency"] == "CRITICAL"  # consistent with the CRITICAL stockout risk
    assert "awaits approval" in order["reason"]


def test_approving_lowers_the_order_and_rejecting_restores_it(client):
    before = _order(client)
    client.post(f"{AMX_URL}/decision", json={"approve": True, **ASHA})
    approved = _order(client)
    transfer = next(t for t in client.get("/api/redistribution").json() if t["id"] == "TR-AMX-BA")
    assert (
        approved is None
        or approved["inventory_position"] == before["inventory_position"] + transfer["quantity"]
    )
    client.post(f"{AMX_URL}/decision", json={"approve": False, **ASHA, "note": "Truck unavailable"})
    restored = _order(client)
    for field in ("inventory_position", "quantity", "urgency", "order_by"):
        assert restored[field] == before[field]
    assert "awaits approval" not in restored["reason"]  # a rejected proposal is no longer pending


def test_rejected_transfer_is_not_recommended(client):
    client.post(f"{AMX_URL}/decision", json={"approve": False, **ASHA})
    insight = next(i for i in client.get("/api/insights").json() if i["id"] == "INS-S-A-AMX")
    assert not any("TR-AMX-BA" in action for action in insight["recommended_actions"])


def test_approved_transfer_is_recommended_for_dispatch(client):
    client.post(f"{AMX_URL}/decision", json={"approve": True, **ASHA})
    insight = next(i for i in client.get("/api/insights").json() if i["id"] == "INS-S-A-AMX")
    assert any(
        action.startswith("Execute approved transfer TR-AMX-BA") for action in insight["recommended_actions"]
    )


def test_execute_requires_approval(client):
    response = client.post(f"{AMX_URL}/execute", json=ASHA)
    assert response.status_code == 409
    assert "approved" in response.json()["detail"]


def test_execute_moves_stock_exactly_once(client, repo):
    donor_before = sum(b.quantity for b in repo.batches("FAC-B", "MED-AMX"))
    receiver_before = sum(b.quantity for b in repo.batches("FAC-A", "MED-AMX"))
    client.post(f"{AMX_URL}/decision", json={"approve": True, **ASHA})
    executed = client.post(f"{AMX_URL}/execute", json={**ASHA, "note": "Van 2"}).json()
    moved = executed["quantity"]
    assert executed["status"] == "EXECUTED" and moved > 0
    assert sum(b.quantity for b in repo.batches("FAC-B", "MED-AMX")) == donor_before - moved
    assert sum(b.quantity for b in repo.batches("FAC-A", "MED-AMX")) == receiver_before + moved
    # Idempotent: a retried request cannot move the stock twice.
    assert client.post(f"{AMX_URL}/execute", json=ASHA).status_code == 409
    assert client.post(f"{AMX_URL}/decision", json={"approve": True, **ASHA}).status_code == 409
    assert sum(b.quantity for b in repo.batches("FAC-A", "MED-AMX")) == receiver_before + moved
    # Forecasts now see the delivered stock, and the executed transfer is not re-proposed.
    forecast = client.get("/api/forecasts/FAC-A/MED-AMX").json()
    assert forecast["usable_stock"] == receiver_before + moved
    statuses = [t["status"] for t in client.get("/api/redistribution").json() if t["id"] == "TR-AMX-BA"]
    assert statuses == ["EXECUTED"]


def test_audit_trail_records_who_did_what(client):
    client.post(f"{AMX_URL}/decision", json={"approve": True, **ASHA, "note": "Urgent"})
    client.post(f"{AMX_URL}/execute", json={"approver": "Ravi Kumar"})
    log = client.get("/api/audit").json()
    assert [entry["action"] for entry in log] == ["EXECUTED", "APPROVED"]  # newest first
    assert log[1]["actor"] == "Asha Rao (demo mode)" and log[1]["note"] == "Urgent"
    assert log[0]["actor"].startswith("Ravi Kumar") and log[0]["transfer_id"] == "TR-AMX-BA"
    assert client.get("/api/audit", params={"limit": 1}).json() == log[:1]


def test_dispatch_note_lists_batches(client):
    assert client.get(f"{AMX_URL}/dispatch-note").status_code == 409  # not approved yet
    client.post(f"{AMX_URL}/decision", json={"approve": True, **ASHA})
    note = client.get(f"{AMX_URL}/dispatch-note")
    assert note.status_code == 200 and note.headers["content-type"].startswith("text/plain")
    assert "B-AMX-01" in note.text and "Facility A" in note.text and "Total:" in note.text
    assert client.get("/api/transfers/TR-AMX-ZZ/dispatch-note").status_code == 404


@pytest.mark.parametrize(
    "payload",
    [{"approve": True, "approver": "<script>"}, {"approve": True, "approver": "x"}, {"approve": "maybe"}],
)
def test_decision_payload_is_validated(client, payload):
    assert client.post(f"{AMX_URL}/decision", json=payload).status_code == 422


def test_redistribution_filters_by_status(client):
    client.post(f"{AMX_URL}/decision", json={"approve": True, **ASHA})
    approved = client.get("/api/redistribution", params={"status": "APPROVED"}).json()
    assert [t["id"] for t in approved] == ["TR-AMX-BA"]


# ------------------------------------------------------------ authorisation
@pytest.fixture
def secured(repo) -> TestClient:
    return TestClient(create_app(settings=Settings(approver_token="s3cret-token"), repo=repo))


@pytest.mark.parametrize("header", [None, "Bearer wrong", "Basic s3cret-token", "s3cret-token"])
def test_approvals_need_the_token(secured, header):
    headers = {"Authorization": header} if header else {}
    for action, body in (("decision", {"approve": True}), ("execute", {})):
        response = secured.post(f"{AMX_URL}/{action}", json=body, headers=headers)
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"


def test_valid_token_is_accepted_and_audited_without_demo_flag(secured):
    auth = {"Authorization": "Bearer s3cret-token"}
    assert secured.get("/api/health").json()["approvals_protected"] is True
    response = secured.post(f"{AMX_URL}/decision", json={"approve": True, **ASHA}, headers=auth)
    assert response.status_code == 200
    assert secured.get("/api/audit").json()[0]["actor"] == "Asha Rao"


def test_reads_stay_public_when_protected(secured):
    assert secured.get("/api/redistribution").status_code == 200
