"""Scoped hash-chain audit timeline endpoint (Owner: BE2, Sprint 2 BE-06)."""

from __future__ import annotations

from fastapi import APIRouter

from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import RunAuditResponse
from dataguard.core.base import ServiceNotReadyError

router = APIRouter(prefix="/runs", tags=["audit"])


@router.get(
    "/{run_id}/audit",
    response_model=RunAuditResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Fetch scoped hash-chain audit timeline and commit receipt",
)
def get_run_audit(run_id: str) -> RunAuditResponse:
    _ = run_id
    raise ServiceNotReadyError(
        "GET /api/v1/runs/{run_id}/audit", owner="BE2", planned_sprint="S2 BE-06"
    )
