"""Runs, retry, and trace endpoints (Owner: BE4, planned Sprint 2 BE-08 & Sprint 3 BE-12)."""

from __future__ import annotations

from fastapi import APIRouter, Header

from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import (
    CreateRunRequest,
    CreateRunResponse,
    RetryRunResponse,
    RunDetailResponse,
    RunTraceResponse,
)
from dataguard.core.base import ServiceNotReadyError

router = APIRouter(prefix="/runs", tags=["runs"])


@router.post(
    "",
    response_model=CreateRunResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Create and synchronously prepare a reconciliation run (supports Idempotency-Key)",
)
def create_run(
    _payload: CreateRunRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> CreateRunResponse:
    _ = idempotency_key
    raise ServiceNotReadyError("POST /api/v1/runs", owner="BE4", planned_sprint="S2 BE-08")


@router.get(
    "/{run_id}",
    response_model=RunDetailResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Fetch full run outcome (status, plan, violations, trace, diff, edits, receipt)",
)
def get_run(run_id: str) -> RunDetailResponse:
    _ = run_id
    raise ServiceNotReadyError("GET /api/v1/runs/{run_id}", owner="BE4", planned_sprint="S2 BE-08")


@router.post(
    "/{run_id}/retry",
    response_model=RetryRunResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Create a new linked run from refreshed baseline after drift or eligible review",
)
def retry_run(run_id: str) -> RetryRunResponse:
    _ = run_id
    raise ServiceNotReadyError(
        "POST /api/v1/runs/{run_id}/retry", owner="BE4", planned_sprint="S3 BE-12"
    )


@router.get(
    "/{run_id}/trace",
    response_model=RunTraceResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Fetch scoped graph events, policy SMT witnesses, and EPCR repair trace",
)
def get_run_trace(run_id: str) -> RunTraceResponse:
    _ = run_id
    raise ServiceNotReadyError(
        "GET /api/v1/runs/{run_id}/trace", owner="BE4", planned_sprint="S3 BE-12"
    )
