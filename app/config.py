"""Application settings, loaded once from environment variables.

Secrets (the optional Groq API key) are only ever read from the environment and
are never logged or returned by the API.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


def _clean(raw: str | None) -> str:
    return (raw or "").strip().strip("\"'").strip()


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    try:
        return float(raw) if raw is not None else default
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    try:
        return int(raw) if raw is not None else default
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    """Tunable business rules and integration settings."""

    app_name: str = "MediFlow"
    # Optional LLM integration (Groq free tier, OpenAI-compatible endpoint).
    groq_api_key: str | None = None
    groq_model: str = "openai/gpt-oss-120b"
    groq_url: str = "https://api.groq.com/openai/v1/chat/completions"
    llm_timeout_seconds: float = 12.0

    # Forecasting / inventory policy.
    history_days: int = 90
    # Must exceed the 90-day expiry window so late-expiring batches are simulated too.
    forecast_horizon_days: int = 120
    safety_days: int = 7  # buffer added on top of supplier lead time
    service_level_z: float = 1.65  # ~95% cycle service level
    review_period_days: int = 30  # procurement covers this many days after lead time

    # Redistribution constraints.
    max_transfer_distance_km: float = 120.0
    min_transfer_units: int = 5
    road_km_per_day: float = 250.0

    # Abuse protection for the assistant and what-if endpoints.
    assistant_max_chars: int = 500
    assistant_rate_limit_per_minute: int = 20
    scenario_rate_limit_per_minute: int = 60
    allowed_origins: tuple[str, ...] = ()
    # Behind a reverse proxy (Render, Cloud Run) the real client IP is the entry the
    # proxy appended last to X-Forwarded-For. Off by default: never trust it blindly.
    trust_proxy_headers: bool = False

    # Human-in-the-loop approvals. When set, approving/executing a transfer needs
    # "Authorization: Bearer <token>". When unset the app runs in open demo mode.
    approver_token: str | None = None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Build settings from the environment (cached for the process lifetime)."""
    origins = tuple(o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip())
    return Settings(
        # Strip whitespace/quotes that often sneak in when pasting keys into a host dashboard.
        groq_api_key=_clean(os.getenv("GROQ_API_KEY")) or None,
        groq_model=_clean(os.getenv("GROQ_MODEL")) or Settings.groq_model,
        max_transfer_distance_km=_env_float("MAX_TRANSFER_DISTANCE_KM", Settings.max_transfer_distance_km),
        safety_days=_env_int("SAFETY_DAYS", Settings.safety_days),
        assistant_rate_limit_per_minute=_env_int(
            "ASSISTANT_RATE_LIMIT_PER_MINUTE", Settings.assistant_rate_limit_per_minute
        ),
        allowed_origins=origins,
        trust_proxy_headers=_clean(os.getenv("TRUST_PROXY_HEADERS")).lower() in {"1", "true", "yes"},
        approver_token=_clean(os.getenv("APPROVER_TOKEN")) or None,
    )
