"""Runs, retry, and trace endpoints (Owner: BE4, planned Sprint 2 BE-08 & Sprint 3 BE-12)."""

from __future__ import annotations

from contextlib import closing

from fastapi import APIRouter, Depends, Header, HTTPException

from dataguard.api.deps import get_settings, require_principal
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import (
    CreateRunRequest,
    CreateRunResponse,
    RetryRunResponse,
    RunDetailResponse,
    RunTraceResponse,
)
from dataguard.core.base import ServiceNotReadyError
from dataguard.core.execution import RunOutcome
from dataguard.core.policy_model import Principal
from dataguard.core.settings import AppSettings
from dataguard.db.connection import get_connection
from dataguard.simulation.adapters import (
    RunNotFoundOrOutOfScopeError,
    load_scoped_run_outcome,
)

router = APIRouter(prefix="/runs", tags=["runs"])
RUN_READ_RESPONSES = {
    code: response for code, response in STANDARD_ERROR_RESPONSES.items() if code != 501
}


def _require_run_outcome(
    run_id: str,
    principal: Principal = Depends(require_principal),
    settings: AppSettings = Depends(get_settings),
) -> RunOutcome:
    db_path = settings.resolved_db_path
    try:
        with closing(get_connection(db_path, read_only=True)) as conn:
            return load_scoped_run_outcome(conn, principal, run_id)
    except (FileNotFoundError, RunNotFoundOrOutOfScopeError) as exc:
        raise HTTPException(status_code=404, detail="Run not found.") from exc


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
    responses=RUN_READ_RESPONSES,
    summary="Fetch full run outcome (status, plan, violations, trace, diff, edits, receipt)",
)
def get_run(outcome: RunOutcome = Depends(_require_run_outcome)) -> RunDetailResponse:
    return RunDetailResponse.model_validate(outcome.model_dump())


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
    responses=RUN_READ_RESPONSES,
    summary="Fetch scoped persisted run events, violations, and repairs",
)
def get_run_trace(outcome: RunOutcome = Depends(_require_run_outcome)) -> RunTraceResponse:
    return RunTraceResponse(
        run_id=outcome.run_id,
        status=outcome.status,
        events=outcome.trace,
        violations=outcome.violations,
        repairs=outcome.repairs,
    )
