"""Deterministic reconciliation report generator (committed or explicitly simulated-only)."""

from __future__ import annotations

from typing import Any, Literal

from dataguard.api.inspection import RunView, allocated
from dataguard.api.schemas import ReportResponse, ReportTimelineItem


def build_report_attachments(view: RunView) -> dict[str, Any]:
    """Return all 5 canonical JSON attachments for a run (PDF §8 / Figma 6.1)."""
    rev = view.revisions.get(view.run.revision)
    attachments: dict[str, Any] = {
        "audit_log.json": [e.model_dump(mode="json") for e in view.run.trace],
    }
    if rev is not None:
        attachments.update(
            {
                "execution_plan.json": rev.plan.model_dump(mode="json"),
                "policy_decision.json": rev.decision.model_dump(mode="json"),
                "simulation_diff.json": (
                    [c.model_dump(mode="json") for c in rev.simulation.diff]
                    if rev.simulation
                    else []
                ),
                "repair_result.json": [rep.model_dump(mode="json") for rep in view.run.repairs],
            }
        )
    return attachments


def build_run_report(
    view: RunView,
    *,
    format: Literal["json", "markdown"] = "json",
) -> ReportResponse:
    """Build deterministic ReportResponse with totals, cases, timeline, and attachments."""
    r = view.run
    basis: Literal["COMMITTED", "SIMULATED_ONLY"] = "COMMITTED" if r.receipt else "SIMULATED_ONLY"
    basis_label = "Đã ghi sổ" if basis == "COMMITTED" else "Chỉ mô phỏng"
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
    timeline = [
        ReportTimelineItem(
            at=e.timestamp,
            actor=e.actor_id,
            stage=e.stage,
            label=str(e.payload.get("message") or e.event_type),
        )
        for e in r.trace
    ]
    attachments = build_report_attachments(view)
    md = (
        f"# Báo cáo đối soát {r.run_id} ({basis_label})\n\n"
        f"- Trạng thái: {r.status.value}\n"
        f"- Cần đối soát (VND): {total}\n"
        f"- Đã phân bổ (VND): {amount}\n"
        f"- Chưa giải quyết (VND): {view.residual}\n"
        f"- Số case còn mở: {len(unresolved)}\n"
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
        files=sorted(attachments.keys()),
        timeline=timeline,
    )


__all__ = ["build_report_attachments", "build_run_report"]
