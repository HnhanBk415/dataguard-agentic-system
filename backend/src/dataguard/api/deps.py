"""FastAPI shared dependencies (settings, request context, auth boundary placeholder)."""

from __future__ import annotations

from fastapi import Request

from dataguard.core.base import ServiceNotReadyError
from dataguard.core.policy_model import Principal
from dataguard.core.settings import AppSettings, load_settings


def get_settings(request: Request) -> AppSettings:
    """Return AppSettings bound to FastAPI app state."""
    settings = getattr(request.app.state, "settings", None)
    if isinstance(settings, AppSettings):
        return settings
    return load_settings()


def require_principal(_request: Request) -> Principal:
    """Authentication dependency placeholder (BE2 implements real server token auth in BE-02)."""
    raise ServiceNotReadyError(
        "authentication / session verification",
        owner="BE2",
        planned_sprint="S1 BE-02",
    )
