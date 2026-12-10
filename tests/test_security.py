"""Hardening: client-IP trust, rate-limit memory bounds, headers on every response."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.api.rate_limit import RateLimiter
from app.config import Settings
from app.main import create_app

QUESTION = {"question": "what will run out"}


def _codes(client: TestClient, forwarded: list[str]) -> list[int]:
    return [
        client.post("/api/assistant", json=QUESTION, headers={"X-Forwarded-For": f}).status_code
        for f in forwarded
    ]


def test_spoofed_forwarded_for_cannot_bypass_the_limit(repo):
    client = TestClient(create_app(settings=Settings(assistant_rate_limit_per_minute=2), repo=repo))
    assert _codes(client, ["1.1.1.1", "2.2.2.2", "3.3.3.3"]) == [200, 200, 429]


def test_behind_a_proxy_only_the_last_hop_is_trusted(repo):
    settings = Settings(assistant_rate_limit_per_minute=1, trust_proxy_headers=True)
    client = TestClient(create_app(settings=settings, repo=repo))
    # Same real client (last entry) with a different spoofed first entry: still limited.
    assert _codes(client, ["6.6.6.6, 10.0.0.1", "7.7.7.7, 10.0.0.1"]) == [200, 429]
    # A genuinely different client gets its own quota.
    assert _codes(client, ["10.0.0.2"]) == [200]


def test_limiter_evicts_least_recent_client_instead_of_resetting_everyone():
    limiter = RateLimiter(limit=1, window_seconds=60, max_clients=2)
    assert limiter.allow("victim", now=0)
    assert limiter.allow("a", now=1)
    assert limiter.allow("b", now=2)  # evicts only "victim", the least recently seen client
    assert set(limiter._hits) == {"a", "b"}
    assert not limiter.allow("a", now=3)  # the others keep their quota (no global reset)
    assert not limiter.allow("b", now=3)


def test_limiter_refreshes_recency_on_access():
    limiter = RateLimiter(limit=5, window_seconds=60, max_clients=2)
    limiter.allow("keep", now=0)
    limiter.allow("other", now=1)
    limiter.allow("keep", now=2)  # "keep" is now the most recent
    limiter.allow("new", now=3)  # evicts "other"
    assert set(limiter._hits) == {"keep", "new"}


def test_errors_keep_security_headers_and_hide_internals(repo):
    app = create_app(settings=Settings(), repo=repo)

    @app.get("/api/boom")
    def boom() -> None:
        raise RuntimeError("secret internals")

    response = TestClient(app, raise_server_exceptions=False).get("/api/boom")
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert response.headers["Cache-Control"] == "no-store"


def test_hardening_headers_and_head_requests(client):
    response = client.head("/")
    assert response.status_code == 200
    for header in ("Strict-Transport-Security", "Cross-Origin-Resource-Policy", "Permissions-Policy"):
        assert header in response.headers
    assert client.get("/static/app.js").headers["Cache-Control"] == "no-cache"


def test_docs_get_their_own_policy(client):
    assert "cdn.jsdelivr.net" in client.get("/docs").headers["Content-Security-Policy"]


def test_cors_is_opt_in(repo):
    app = create_app(settings=Settings(allowed_origins=("https://ok.example",)), repo=repo)
    response = TestClient(app).options(
        "/api/health",
        headers={"Origin": "https://ok.example", "Access-Control-Request-Method": "GET"},
    )
    assert response.headers["access-control-allow-origin"] == "https://ok.example"
