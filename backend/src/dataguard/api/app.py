"""FastAPI application factory (BE1 foundation bootstrap, BE4 runtime integration)."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from dataguard.api.errors import register_exception_handlers
from dataguard.api.routers import ALL_ROUTERS
from dataguard.core.settings import AppSettings, load_settings


def create_app(settings: AppSettings | None = None) -> FastAPI:
    """Build the FastAPI app with strict CORS, request-id tracing, and /api/v1 routers."""
    app_settings = settings or load_settings()

    app = FastAPI(
        title="DataGuard Agentic System API",
        version="0.1.0-foundation",
        description=(
            "Policy-Aware, Simulation-First and Self-Recovering AI Agent for Business Data "
            "Reconciliation and Safe Remediation (Plan v6.0 — BE-01A Foundation Checkpoint)."
        ),
        openapi_url="/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
    )
    app.state.settings = app_settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
    )

    @app.middleware("http")
    async def _request_id_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        req_id = request.headers.get("X-Request-ID") or f"req-{uuid.uuid4().hex[:12]}"
        request.state.request_id = req_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        return response

    register_exception_handlers(app)

    for router in ALL_ROUTERS:
        app.include_router(router, prefix=app_settings.api_prefix)

    return app


app = create_app()
