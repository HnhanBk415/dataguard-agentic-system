"""FastAPI shared dependencies (settings, auth, policy, simulation, execution, and audit)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from fastapi import Depends, HTTPException, Request, status

from dataguard.audit.trail import AuditTrailService
from dataguard.core.base import ServiceNotReadyError
from dataguard.core.interfaces import ExecutionService, PolicyService, SimulationService
from dataguard.core.plan import Plan
from dataguard.core.policy_model import EffectivePolicy, Principal, Role, TaskScope
from dataguard.core.settings import AppSettings, load_settings
from dataguard.core.simulation import SimulationResult
from dataguard.db.connection import get_connection
from dataguard.policy import DefaultPolicyService

if TYPE_CHECKING:
    from dataguard.identity.session import SessionManager


class _PendingBE3SimulationService:
    """Thin fallback adapter raising canonical 501 when BE3 SimulationService is absent."""

    def simulate_plan(
        self,
        conn: Any,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        *,
        simulated_at: datetime,
    ) -> SimulationResult:
        _ = (conn, plan, policy, principal, scope, simulated_at)
        raise ServiceNotReadyError(
            "SimulationService.simulate_plan",
            owner="BE3",
            planned_sprint="S1 BE-03 / S2 BE-07",
        )

    def execute_plan(
        self,
        conn: Any,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        *,
        simulated_at: datetime,
    ) -> SimulationResult:
        _ = (conn, plan, policy, principal, scope, simulated_at)
        raise ServiceNotReadyError(
            "SimulationService.execute_plan",
            owner="BE3",
            planned_sprint="S1 BE-03 / S2 BE-07",
        )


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
    from dataguard.identity.session import SessionManager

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


def get_simulation_service(
    request: Request,
    policy_service: PolicyService = Depends(get_policy_service),
) -> SimulationService:
    """Resolve app-scoped SimulationService or BE3's runtime implementation if available."""
    svc = getattr(request.app.state, "simulation_service", None)
    if svc is not None:
        return svc

    import dataguard.simulation as sim_pkg

    simulator_cls = getattr(sim_pkg, "Simulator", None)
    if simulator_cls is not None:
        instance = simulator_cls(policy_service=policy_service)
        request.app.state.simulation_service = instance
        return instance

    for attr_name in ("DefaultSimulationService", "SimulationEngine", "SandboxSimulationService"):
        candidate = getattr(sim_pkg, attr_name, None)
        if candidate is not None:
            instance = candidate()
            request.app.state.simulation_service = instance
            return instance

    return _PendingBE3SimulationService()


def get_audit_service(
    request: Request,
    settings: AppSettings = Depends(get_settings),
) -> AuditTrailService:
    """Return app-scoped BE2 AuditTrailService bound to current SQLite DB."""
    svc = getattr(request.app.state, "audit_service", None)
    if isinstance(svc, AuditTrailService) and svc._db_path == settings.resolved_db_path:
        return svc
    svc = AuditTrailService(db_path=settings.resolved_db_path, settings=settings)
    request.app.state.audit_service = svc
    return svc


def get_execution_service(
    request: Request,
    settings: AppSettings = Depends(get_settings),
    policy_service: PolicyService = Depends(get_policy_service),
    session_manager: SessionManager = Depends(get_session_manager),
    simulation_service: SimulationService = Depends(get_simulation_service),
    audit_service: AuditTrailService = Depends(get_audit_service),
) -> ExecutionService:
    """Return app-configured ExecutionService or construct DefaultExecutionService."""
    from dataguard.execution.commit import DefaultExecutionService

    override = getattr(request.app.state, "execution_service", None)
    if override is not None:
        return override

    return DefaultExecutionService(
        db_path=settings.resolved_db_path,
        simulation_service=simulation_service,
        settings=settings,
        policy_service=policy_service,
        session_manager=session_manager,
        audit_trail=audit_service,
    )


def require_principal(
    request: Request,
    settings: AppSettings = Depends(get_settings),
) -> Principal:
    """Verify Authorization: Bearer <token> against server secret, expiry, revocation, and pver."""
    from dataguard.identity.session import AuthenticationError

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
