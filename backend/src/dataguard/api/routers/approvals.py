"""Approval decision and atomic commit endpoints (Owner: BE2, Sprint 2 BE-06)."""

from __future__ import annotations

from fastapi import APIRouter, Header

from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    CommitRunRequest,
    CommitRunResponse,
)
from dataguard.core.base import ServiceNotReadyError

router = APIRouter(prefix="/runs", tags=["approvals-commit"])


@router.post(
    "/{run_id}/decision",
    response_model=ApprovalDecisionResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Record separate approver decision bound to exact package_hash",
)
def decide_run(
    run_id: str,
    _payload: ApprovalDecisionRequest,
) -> ApprovalDecisionResponse:
    _ = run_id
    raise ServiceNotReadyError(
        "POST /api/v1/runs/{run_id}/decision", owner="BE2", planned_sprint="S2 BE-06"
    )


@router.post(
    "/{run_id}/commit",
    response_model=CommitRunResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Revalidate state and atomically commit an approved package (Idempotency-Key required)",
)
def commit_run(
    run_id: str,
    _payload: CommitRunRequest,
    idempotency_key: str = Header(..., min_length=1, alias="Idempotency-Key"),
) -> CommitRunResponse:
    _ = (run_id, idempotency_key)
    raise ServiceNotReadyError(
        "POST /api/v1/runs/{run_id}/commit", owner="BE2", planned_sprint="S2 BE-06"
    )
