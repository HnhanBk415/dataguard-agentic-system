"""POST /api/v1/session (Owner: BE2, planned Sprint 1 BE-02)."""

from __future__ import annotations

from fastapi import APIRouter

from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import SessionLoginRequest, SessionLoginResponse
from dataguard.core.base import ServiceNotReadyError

router = APIRouter(tags=["session"])


@router.post(
    "/session",
    response_model=SessionLoginResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Authenticate demo account and issue expiring server token",
)
def create_session(_payload: SessionLoginRequest) -> SessionLoginResponse:
    raise ServiceNotReadyError("POST /api/v1/session", owner="BE2", planned_sprint="S1 BE-02")
