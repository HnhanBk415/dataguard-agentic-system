"""Plan diff endpoint (Owner: BE3, Sprint 2 BE-07)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Path, status

from dataguard.api.deps import get_settings, require_principal
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import PlanDiffResponse
from dataguard.core.policy_model import Principal
from dataguard.core.settings import AppSettings
from dataguard.db.connection import get_connection
from dataguard.simulation.adapters import RunNotFoundOrOutOfScopeError, SimulationDiffService

router = APIRouter(prefix="/runs", tags=["diff"])
_diff_service = SimulationDiffService()


@router.get(
    "/{run_id}/plans/{rev}/diff",
    response_model=PlanDiffResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Fetch scoped predicted or committed before-after row diff for a plan revision",
)
def get_plan_diff(
    run_id: str,
    rev: int = Path(..., ge=0),
    principal: Principal = Depends(require_principal),
    settings: AppSettings = Depends(get_settings),
) -> PlanDiffResponse:
    db_path = settings.resolved_db_path
    if not db_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found.",
        )

    conn = get_connection(db_path, read_only=True)
    try:
        return _diff_service.get_plan_diff(conn, principal, run_id, rev)
    except RunNotFoundOrOutOfScopeError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    finally:
        conn.close()
