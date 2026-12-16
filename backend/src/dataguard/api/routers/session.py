"""POST /api/v1/session (Owner: BE2, Sprint 1 BE-02)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from dataguard.api.deps import get_session_manager
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import SessionLoginRequest, SessionLoginResponse
from dataguard.identity.session import AuthenticationError, SessionManager

router = APIRouter(tags=["session"])


@router.post(
    "/session",
    response_model=SessionLoginResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Authenticate demo account and issue expiring server token",
)
def create_session(
    payload: SessionLoginRequest,
    session_manager: SessionManager = Depends(get_session_manager),
) -> SessionLoginResponse:
    """Authenticate a local demo account and issue an expiring HMAC-signed Bearer token."""
    try:
        return session_manager.authenticate(payload.username, payload.password)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc
