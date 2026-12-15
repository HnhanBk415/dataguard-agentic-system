"""Plan diff endpoint (Owner: BE3, Sprint 2 BE-07)."""

from __future__ import annotations

from fastapi import APIRouter, Path

from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import PlanDiffResponse
from dataguard.core.base import ServiceNotReadyError

router = APIRouter(prefix="/runs", tags=["diff"])


@router.get(
    "/{run_id}/plans/{rev}/diff",
    response_model=PlanDiffResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Fetch scoped predicted or committed before-after row diff for a plan revision",
)
def get_plan_diff(
    run_id: str,
    rev: int = Path(..., ge=0),
) -> PlanDiffResponse:
    _ = (run_id, rev)
    raise ServiceNotReadyError(
        "GET /api/v1/runs/{run_id}/plans/{rev}/diff", owner="BE3", planned_sprint="S2 BE-07"
    )
