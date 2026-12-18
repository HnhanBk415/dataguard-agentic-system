"""Reconciliation report endpoint (Owner: BE1, Sprint 2 BE-05)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.inspection import RunView, allocated, run_view
from dataguard.api.schemas import ReportResponse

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
    r = view.run
    if not view.snapshot:
        raise HTTPException(409, "No scoped reconciliation snapshot for this run.")
    basis = "COMMITTED" if r.receipt else "SIMULATED_ONLY"
    total = sum(view.snapshot["orders"].values())
    amount = allocated(r) + view.snapshot.get("baseline_allocated", 0)
    paid = {
        c.pk
        for c in (r.receipt.committed_diff if r.receipt else r.diff)
        if c.table == "orders" and (c.after or {}).get("payment_status") == "Paid"
    }
    unresolved = [
        c for c in r.cases if not (c.order_id in paid and c.discrepancy_type == "STATUS_MISMATCH")
    ]
    md = (
        f"# {r.run_id} ({basis})\n\n"
        f"- Orders (VND): {total}\n- Allocated (VND): {amount}\n"
        f"- Unresolved (VND): {view.residual}\n- Cases: {len(unresolved)}\n"
    )
    return ReportResponse(
        run_id=r.run_id,
        format=format,
        basis=basis,
        status=r.status,
        total_orders_vnd=total,
        total_allocated_vnd=amount,
        total_unresolved_vnd=view.residual,
        unresolved_cases=unresolved,
        evidence_ids=view.snapshot["evidence"],
        receipt=r.receipt,
        branch_ids=view.record.branch_ids,
        plan_revision=r.revision,
        markdown=md if format == "markdown" else None,
        files=list(_files(view)),
    )


def _files(view: RunView):
    rev = view.revisions.get(view.run.revision)
    if not rev:
        return {}
    return {
        "execution_plan.json": rev.plan,
        "policy_decision.json": rev.decision,
        "simulation_diff.json": rev.simulation.diff if rev.simulation else [],
        "repair_result.json": view.run.repairs,
    }


@router.get("/{run_id}/report/files/{name}")
def report_file(name: str, view: RunView = Depends(run_view)):
    files = _files(view)
    if name not in files:
        raise HTTPException(404, "Attachment not found.")
    return files[name]
