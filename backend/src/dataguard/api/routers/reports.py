"""Reconciliation report endpoint (Owner: BE1, Sprint 2 BE-05)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.inspection import RunView, run_view
from dataguard.api.schemas import ReportResponse
from dataguard.reporting.report import build_report_attachments, build_run_report

router = APIRouter(prefix="/runs", tags=["reports"])


@router.get(
    "/{run_id}/report",
    response_model=ReportResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Fetch deterministic reconciliation report (committed or explicitly labeled simulated)",
)
def get_run_report(
    view: RunView = Depends(run_view),
    format: Literal["json", "markdown"] = Query(default="json"),
) -> ReportResponse:
    if not view.snapshot:
        raise HTTPException(409, "No scoped reconciliation snapshot for this run.")
    return build_run_report(view, format=format)


@router.get("/{run_id}/report/files/{name}")
def report_file(name: str, view: RunView = Depends(run_view)):
    files = build_report_attachments(view)
    if name not in files:
        raise HTTPException(404, "Attachment not found.")
    return files[name]
