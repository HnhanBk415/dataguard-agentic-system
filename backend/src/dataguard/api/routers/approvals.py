"""Approval decision and atomic commit endpoints (Owner: BE2, Sprint 2 BE-06)."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, status

from dataguard.api.deps import get_execution_service, get_settings, require_principal
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    CommitRunRequest,
    CommitRunResponse,
    CommitStepItem,
    DriftFieldChange,
)
from dataguard.core.execution import RunStatus
from dataguard.core.interfaces import ExecutionService
from dataguard.core.policy_model import Principal
from dataguard.core.settings import AppSettings
from dataguard.db.connection import get_connection
from dataguard.execution.approval import (
    ExecutionConflictError,
    ExecutionForbiddenError,
    ExecutionNotFoundError,
    ExecutionValidationError,
)
from dataguard.execution.commit import ExecutionDriftError, ExecutionRollbackError

router = APIRouter(prefix="/runs", tags=["approvals-commit"])

_STANDARD_COMMIT_STEPS: tuple[tuple[str, str], ...] = (
    ("check_approved", "Kiểm tra gói đã duyệt"),
    ("revalidate_authority", "Kiểm tra lại quyền hiện tại"),
    ("revalidate_drift", "Kiểm tra dữ liệu và chứng cứ"),
    ("begin_immediate", "Mở một giao dịch duy nhất"),
    ("execute_plan", "Ghi đúng kế hoạch đã duyệt"),
    ("verify_diff_match", "So khớp thay đổi thực tế với diff"),
    ("commit_tx", "Hoàn tất giao dịch"),
)


def _lookup_package_expiry(settings: AppSettings, package_hash: str) -> datetime | None:
    if not settings.resolved_db_path.is_file():
        return None
    with closing(get_connection(settings.resolved_db_path, read_only=True)) as conn:
        row = conn.execute(
            "SELECT expires_at FROM approval_packages WHERE package_hash = ?",
            (package_hash,),
        ).fetchone()
    if row is None or not row["expires_at"]:
        return None
    return datetime.fromisoformat(str(row["expires_at"]))


def _extract_drift_changes(exc: ExecutionDriftError) -> list[DriftFieldChange]:
    changes: list[DriftFieldChange] = []
    for v in exc.violations:
        for rk in v.resource_keys or ["system_state:data_version"]:
            if ":" in rk:
                tbl, pk = rk.split(":", 1)
            else:
                tbl, pk = "system_state", rk
            changes.append(
                DriftFieldChange(
                    table=tbl,
                    pk=pk,
                    field="version" if tbl == "system_state" else "state",
                    at_approval="approved_snapshot",
                    current=v.sanitized_detail,
                )
            )
    if not changes and exc.reasons:
        for r in exc.reasons:
            changes.append(
                DriftFieldChange(
                    table="system_state",
                    pk="1",
                    field="data_version",
                    at_approval="expected",
                    current=r,
                )
            )
    return changes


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
    settings: AppSettings = Depends(get_settings),
) -> ApprovalDecisionResponse:
    """Record an immutable human approval or rejection bound to exact package_hash."""
    if not payload.approved and not payload.reason.strip():
        raise HTTPException(
            status_code=422,
            detail="Reason is required when rejecting an approval package.",
        )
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

    expires_at = _lookup_package_expiry(settings, decision.package_hash)
    return ApprovalDecisionResponse(
        run_id=run_id,
        package_hash=decision.package_hash,
        status=RunStatus.APPROVED if decision.approved else RunStatus.REJECTED,
        approved=decision.approved,
        approver_id=decision.approver_id,
        decided_at=decision.decided_at,
        expires_at=expires_at,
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
            commit_steps=[
                CommitStepItem(step=step, label=label, passed=True)
                for step, label in _STANDARD_COMMIT_STEPS
            ],
            drift_changes=[],
        )
    except ExecutionDriftError as exc:
        return CommitRunResponse(
            run_id=run_id,
            status=RunStatus.DRIFTED,
            receipt=None,
            drift_detected=True,
            rolled_back=False,
            reason=str(exc),
            commit_steps=[
                CommitStepItem(step="check_approved", label="Kiểm tra gói đã duyệt", passed=True),
                CommitStepItem(
                    step="revalidate_authority", label="Kiểm tra lại quyền hiện tại", passed=True
                ),
                CommitStepItem(
                    step="revalidate_drift", label="Kiểm tra dữ liệu và chứng cứ", passed=False
                ),
            ],
            drift_changes=_extract_drift_changes(exc),
        )
    except ExecutionRollbackError as exc:
        return CommitRunResponse(
            run_id=run_id,
            status=RunStatus.ROLLED_BACK,
            receipt=None,
            drift_detected=False,
            rolled_back=True,
            reason=str(exc),
            commit_steps=[
                CommitStepItem(
                    step="execute_plan", label="Ghi đúng kế hoạch đã duyệt", passed=False
                ),
                CommitStepItem(
                    step="rollback_tx", label="Hoàn tác toàn bộ giao dịch", passed=True
                ),
            ],
            drift_changes=[],
        )
    except ExecutionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ExecutionForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ExecutionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ExecutionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
