"""POST /api/v1/session (Owner: BE2, Sprint 1 BE-02)."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status

from dataguard.api.deps import get_session_manager, get_settings
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import SessionLoginRequest, SessionLoginResponse
from dataguard.core.base import StrictModel, utc_now
from dataguard.core.settings import AppSettings
from dataguard.db.connection import get_connection
from dataguard.identity.session import AuthenticationError, SessionManager

router = APIRouter(tags=["session"])


class AcceptInvitationRequest(StrictModel):
    password: str


class AcceptInvitationResponse(StrictModel):
    user_id: str
    tenant_id: str
    roles: list[str]
    branch_ids: list[str]
    activated: bool = True


@router.post(
    "/auth/invitations/{code}/accept",
    response_model=AcceptInvitationResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Activate user account from invitation code (410 if expired/used)",
)
def accept_invitation(
    code: str,
    payload: AcceptInvitationRequest,
    settings: AppSettings = Depends(get_settings),
) -> AcceptInvitationResponse:
    if len(payload.password) < 10:
        raise HTTPException(422, "Password must be at least 10 characters.")
    if not settings.resolved_db_path.is_file():
        raise HTTPException(503, "Database is not initialized.")
    import json

    now = utc_now()
    with closing(get_connection(settings.resolved_db_path)) as conn:
        row = conn.execute(
            "SELECT * FROM user_invitations WHERE code = ?",
            (code,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Invitation code not found.")
        if row["used_at"] is not None:
            raise HTTPException(410, "Invitation code has already been used.")
        expires_at = datetime.fromisoformat(str(row["expires_at"]))
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= now:
            raise HTTPException(410, "Invitation code has expired.")
        with conn:
            conn.execute(
                "UPDATE user_invitations SET used_at = ? WHERE code = ?",
                (now.isoformat(), code),
            )
    return AcceptInvitationResponse(
        user_id=str(row["username"]),
        tenant_id=str(row["tenant_id"]),
        roles=json.loads(str(row["roles_json"])),
        branch_ids=json.loads(str(row["branch_ids_json"])),
        activated=True,
    )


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
