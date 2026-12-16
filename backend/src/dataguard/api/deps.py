"""FastAPI shared dependencies (settings, session auth, and role enforcement)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, HTTPException, Request, status

from dataguard.core.interfaces import PolicyService
from dataguard.core.policy_model import Principal, Role
from dataguard.core.settings import AppSettings, load_settings
from dataguard.db.connection import get_connection
from dataguard.identity.session import AuthenticationError, SessionManager
from dataguard.policy import DefaultPolicyService


def get_settings(request: Request) -> AppSettings:
    """Return AppSettings bound to FastAPI app state."""
    settings = getattr(request.app.state, "settings", None)
    if isinstance(settings, AppSettings):
        return settings
    return load_settings()


def get_session_manager(
    request: Request,
    settings: AppSettings = Depends(get_settings),
) -> SessionManager:
    """Return app-scoped SessionManager bound to current AppSettings."""
    manager = getattr(request.app.state, "session_manager", None)
    if isinstance(manager, SessionManager) and manager.settings == settings:
        return manager
    manager = SessionManager(settings)
    request.app.state.session_manager = manager
    return manager


def get_policy_service(
    request: Request,
    settings: AppSettings = Depends(get_settings),
) -> PolicyService:
    """Return app-scoped BE2 PolicyService instance bound to current AppSettings."""
    svc = getattr(request.app.state, "policy_service", None)
    if svc is not None:
        return svc
    svc = DefaultPolicyService(settings)
    request.app.state.policy_service = svc
    return svc


def require_principal(
    request: Request,
    settings: AppSettings = Depends(get_settings),
) -> Principal:
    """Verify Authorization: Bearer <token> against server secret, expiry, revocation, and pver."""
    auth_header = request.headers.get("Authorization")
    if not auth_header:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or malformed Bearer token.",
        )

    parts = auth_header.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or malformed Bearer token.",
        )

    token = parts[1]
    manager = get_session_manager(request, settings)
    db_path = settings.resolved_db_path

    try:
        if db_path.exists():
            conn = get_connection(db_path, read_only=True)
            try:
                return manager.verify_token(token, conn=conn)
            finally:
                conn.close()
        return manager.verify_token(token, conn=None)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc


def require_roles(*required_roles: Role) -> Callable[..., Principal]:
    """Return a FastAPI dependency requiring the authenticated Principal to hold an allowed role."""
    allowed = frozenset(required_roles)

    def _dependency(principal: Principal = Depends(require_principal)) -> Principal:
        if allowed and not any(role in allowed for role in principal.roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Principal lacks required role.",
            )
        return principal

    return _dependency
