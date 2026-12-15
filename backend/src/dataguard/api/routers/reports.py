"""Reconciliation report endpoint (Owner: BE1, Sprint 2 BE-05)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query

from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import ReportResponse
from dataguard.core.base import ServiceNotReadyError

router = APIRouter(prefix="/runs", tags=["reports"])


@router.get(
    "/{run_id}/report",
    response_model=ReportResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Fetch deterministic reconciliation report (committed or explicitly labeled simulated)",
)
def get_run_report(
    run_id: str,
    format: Literal["json", "markdown"] = Query(default="json"),
) -> ReportResponse:
    _ = (run_id, format)
    raise ServiceNotReadyError(
        "GET /api/v1/runs/{run_id}/report", owner="BE1", planned_sprint="S2 BE-05"
    )
