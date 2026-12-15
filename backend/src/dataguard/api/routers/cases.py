"""Cases, evidence, and match confirmation endpoints (BE1: S2 BE-05 & S3 BE-09)."""

from __future__ import annotations

from fastapi import APIRouter

from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import (
    ConfirmMatchRequest,
    ConfirmMatchResponse,
    RunCasesResponse,
    RunEvidenceResponse,
)
from dataguard.core.base import ServiceNotReadyError

router = APIRouter(prefix="/runs", tags=["cases-evidence"])


@router.get(
    "/{run_id}/cases",
    response_model=RunCasesResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="List scoped discrepancy cases and evidence references for a run",
)
def get_run_cases(run_id: str) -> RunCasesResponse:
    _ = run_id
    raise ServiceNotReadyError(
        "GET /api/v1/runs/{run_id}/cases", owner="BE1", planned_sprint="S2 BE-05"
    )


@router.get(
    "/{run_id}/evidence/{evidence_id}",
    response_model=RunEvidenceResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Inspect scoped evidence record, source locator, claim, and eligibility",
)
def get_run_evidence(run_id: str, evidence_id: str) -> RunEvidenceResponse:
    _ = (run_id, evidence_id)
    raise ServiceNotReadyError(
        "GET /api/v1/runs/{run_id}/evidence/{evidence_id}", owner="BE1", planned_sprint="S2 BE-05"
    )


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
