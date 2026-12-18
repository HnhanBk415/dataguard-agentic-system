"""Cases, evidence, and match confirmation endpoints (BE1: S2 BE-05 & S3 BE-09)."""

from __future__ import annotations

from contextlib import closing

from fastapi import APIRouter, Depends, HTTPException

from dataguard.api.deps import get_settings, require_principal
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.inspection import RunView, run_view
from dataguard.api.schemas import (
    ConfirmMatchRequest,
    ConfirmMatchResponse,
    RunCasesResponse,
    RunEvidenceResponse,
)
from dataguard.core.base import ServiceNotReadyError
from dataguard.core.policy_model import Principal, TaskScope
from dataguard.core.settings import AppSettings
from dataguard.data_engine.read_service import SqliteReadBackend
from dataguard.db.connection import get_connection

router = APIRouter(prefix="/runs", tags=["cases-evidence"])


@router.get(
    "/{run_id}/cases",
    response_model=RunCasesResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="List scoped discrepancy cases and evidence references for a run",
)
def get_run_cases(view: RunView = Depends(run_view)) -> RunCasesResponse:
    return RunCasesResponse(run_id=view.run.run_id, cases=view.run.cases)


@router.get(
    "/{run_id}/evidence/{evidence_id}",
    response_model=RunEvidenceResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Inspect scoped evidence record, source locator, claim, and eligibility",
)
def get_run_evidence(
    evidence_id: str,
    view: RunView = Depends(run_view),
    principal: Principal = Depends(require_principal),
    settings: AppSettings = Depends(get_settings),
) -> RunEvidenceResponse:
    if evidence_id not in view.snapshot.get("evidence", []):
        raise HTTPException(404, "Evidence not found.")
    scope = TaskScope.model_validate(view.snapshot["scope"])
    with closing(get_connection(settings.resolved_db_path, read_only=True)) as db:
        ev = SqliteReadBackend().get_evidence(db, principal, scope, evidence_id)
    if not ev:
        raise HTTPException(404, "Evidence not found.")
    return RunEvidenceResponse(run_id=view.run.run_id, evidence=ev)


@router.post(
    "/{run_id}/matches/confirm",
    response_model=ConfirmMatchResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Confirm or reject an existing ambiguous match candidate (expected_version checked)",
)
def confirm_run_match(
    run_id: str,
    _payload: ConfirmMatchRequest,
) -> ConfirmMatchResponse:
    _ = run_id
    raise ServiceNotReadyError(
        "POST /api/v1/runs/{run_id}/matches/confirm", owner="BE1", planned_sprint="S3 BE-09"
    )
