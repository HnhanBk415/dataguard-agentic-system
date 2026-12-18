"""Approval decision and atomic commit endpoints (Owner: BE2, Sprint 2 BE-06)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, status

from dataguard.api.deps import get_execution_service, require_principal
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    CommitRunRequest,
    CommitRunResponse,
)
from dataguard.core.execution import RunStatus
from dataguard.core.interfaces import ExecutionService
from dataguard.core.policy_model import Principal
from dataguard.execution.approval import (
    ExecutionConflictError,
    ExecutionForbiddenError,
    ExecutionNotFoundError,
    ExecutionValidationError,
)
from dataguard.execution.commit import ExecutionDriftError, ExecutionRollbackError

router = APIRouter(prefix="/runs", tags=["approvals-commit"])


@router.post(
    "/{run_id}/decision",
    response_model=ApprovalDecisionResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Record separate approver decision bound to exact package_hash",
)
def decide_run(
    run_id: str,
    payload: ApprovalDecisionRequest,
    principal: Principal = Depends(require_principal),
    execution_service: ExecutionService = Depends(get_execution_service),
) -> ApprovalDecisionResponse:
    """Record an immutable human approval or rejection bound to exact package_hash."""
    try:
        decision = execution_service.decide(
            run_id=run_id,
            package_hash=payload.package_hash,
            approver=principal,
            approved=payload.approved,
            reason=payload.reason,
        )
    except ExecutionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ExecutionForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ExecutionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ExecutionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return ApprovalDecisionResponse(
        run_id=run_id,
        package_hash=decision.package_hash,
        status=RunStatus.APPROVED if decision.approved else RunStatus.REJECTED,
        approved=decision.approved,
        approver_id=decision.approver_id,
        decided_at=decision.decided_at,
    )


@router.post(
    "/{run_id}/commit",
    response_model=CommitRunResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Revalidate state and atomically commit an approved package (Idempotency-Key required)",
)
def commit_run(
    run_id: str,
    payload: CommitRunRequest,
    idempotency_key: str = Header(..., min_length=1, alias="Idempotency-Key"),
    principal: Principal = Depends(require_principal),
    execution_service: ExecutionService = Depends(get_execution_service),
) -> CommitRunResponse:
    """Revalidate live authority and state drift, then atomically commit approved diff."""
    try:
        receipt = execution_service.commit(
            run_id=run_id,
            package_hash=payload.package_hash,
            actor=principal,
            idempotency_key=idempotency_key,
        )
        return CommitRunResponse(
            run_id=run_id,
            status=receipt.status,
            receipt=receipt,
            drift_detected=False,
            rolled_back=False,
            reason=None,
        )
    except ExecutionDriftError as exc:
        return CommitRunResponse(
            run_id=run_id,
            status=RunStatus.DRIFTED,
            receipt=None,
            drift_detected=True,
            rolled_back=False,
            reason=str(exc),
        )
    except ExecutionRollbackError as exc:
        return CommitRunResponse(
            run_id=run_id,
            status=RunStatus.ROLLED_BACK,
            receipt=None,
            drift_detected=False,
            rolled_back=True,
            reason=str(exc),
        )
    except ExecutionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ExecutionForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ExecutionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ExecutionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
