"""Scoped hash-chain audit timeline endpoint (Owner: BE2, Sprint 2 BE-06)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from dataguard.api.deps import get_audit_service, require_principal
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import RunAuditResponse
from dataguard.audit.trail import AuditTrailService
from dataguard.core.policy_model import Principal
from dataguard.execution.approval import ExecutionNotFoundError

router = APIRouter(prefix="/runs", tags=["audit"])


@router.get(
    "/{run_id}/audit",
    response_model=RunAuditResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Fetch scoped hash-chain audit timeline and commit receipt",
)
def get_run_audit(
    run_id: str,
    principal: Principal = Depends(require_principal),
    audit_service: AuditTrailService = Depends(get_audit_service),
) -> RunAuditResponse:
    """Return scoped immutable audit timeline, receipt, and cryptographic verification status."""
    try:
        return audit_service.get_run_audit(principal, run_id)
    except ExecutionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
