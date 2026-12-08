"""FastAPI application factory."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.rate_limit import RateLimiter
from app.api.routes import router
from app.config import Settings, get_settings
from app.data.repository import InventoryRepository
from app.data.seed import build_dataset
from app.services.analytics import AnalyticsEngine
from app.services.assistant import SupplyAssistant

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("mediflow")

STATIC_DIR = Path(__file__).parent / "static"

_STRICT_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'self'; "
    "form-action 'self'; frame-ancestors 'none'"
)
# Swagger UI is served from a CDN, so the interactive docs get a slightly wider policy.
_DOCS_CSP = (
    "default-src 'self'; img-src 'self' data: https://fastapi.tiangolo.com; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; frame-ancestors 'none'"
)
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def create_app(settings: Settings | None = None, repo: InventoryRepository | None = None) -> FastAPI:
    settings = settings or get_settings()
    repo = repo or InventoryRepository(build_dataset(history_days=settings.history_days))

    app = FastAPI(
        title=f"{settings.app_name} API",
        description="AI medicine supply intelligence: predict stockouts, reduce expiry "
        "wastage, redistribute surplus and plan procurement.",
        version="1.0.0",
    )
    app.state.engine = AnalyticsEngine(repo, settings)
    app.state.assistant = SupplyAssistant(settings)
    app.state.limiter = RateLimiter(settings.assistant_rate_limit_per_minute)

    app.add_middleware(GZipMiddleware, minimum_size=1024)
    if settings.allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.allowed_origins),
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type"],
        )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        is_docs = path.startswith(("/docs", "/redoc"))
        response.headers["Content-Security-Policy"] = _DOCS_CSP if is_docs else _STRICT_CSP
        response.headers.update(_SECURITY_HEADERS)
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        else:  # static assets: revalidate with ETag so deploys show up immediately
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        # Never leak stack traces or internals to the client.
        logger.exception("Unhandled error on %s", request.url.path)
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    app.include_router(router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    # Warm the analytics cache so the first user request is fast.
    app.state.engine.result()
    logger.info(
        "MediFlow ready (LLM assistant %s)",
        "enabled" if app.state.assistant.llm_enabled else "in offline rule mode",
    )
    return app


app = create_app()
