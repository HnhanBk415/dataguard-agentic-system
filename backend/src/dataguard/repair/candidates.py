"""EPCR candidate evaluation summaries with selection/rejection rationales (Figma 7.5)."""

from __future__ import annotations

from dataguard.core.execution import RepairCandidateSummary
from dataguard.core.plan import Plan, PlanEdit, WriteToolName
from dataguard.core.violation import EditOp


def summarize_candidates(
    original_plan: Plan,
    repaired_plan: Plan | None,
    chosen_edits: list[PlanEdit],
    *,
    violation_summary: str,
) -> tuple[list[RepairCandidateSummary], int | None]:
    """Build deterministic candidate comparison rows for Figma 7.5 (v1, REMOVE, DEFER, chosen)."""
    alloc_orders = sorted(
        {
            str(a.args["order_id"])
            for a in original_plan.actions
            if a.tool == WriteToolName.ALLOCATE_PAYMENT.value
        }
    )
    total_orders = len(alloc_orders)

    candidates: list[RepairCandidateSummary] = [
        RepairCandidateSummary(
            label=f"Giữ nguyên kế hoạch v{original_plan.revision}",
            op=None,
            edits=[],
            orders_fully_paid=0,
            total_target_orders=total_orders,
            feasible=False,
            selected=False,
            rejection_reason=f"Không hợp lệ ({violation_summary})",
        )
    ]

    if not chosen_edits or repaired_plan is None:
        return candidates, None

    primary_op = chosen_edits[0].op
    repaired_alloc_orders = {
        str(a.args["order_id"])
        for a in repaired_plan.actions
        if a.tool == WriteToolName.ALLOCATE_PAYMENT.value
    }
    paid_count = len(repaired_alloc_orders)

    if primary_op != EditOp.REMOVE and total_orders > 0:
        candidates.append(
            RepairCandidateSummary(
                label="REMOVE · bỏ phân bổ cho đơn gây vượt mức",
                op=EditOp.REMOVE,
                edits=[],
                orders_fully_paid=max(0, total_orders - 1),
                total_target_orders=total_orders,
                feasible=False,
                selected=False,
                rejection_reason="Không đạt đủ mục tiêu số đơn được trả đủ",
            )
        )

    if primary_op != EditOp.DEFER and total_orders > 0:
        candidates.append(
            RepairCandidateSummary(
                label="DEFER · hoãn đơn gây vượt mức sang chờ kiểm tra",
                op=EditOp.DEFER,
                edits=[],
                orders_fully_paid=max(0, total_orders - 1),
                total_target_orders=total_orders,
                feasible=True,
                selected=False,
                rejection_reason="Khả thi nhưng kém tối ưu hơn phương án được chọn",
            )
        )

    op_label_map = {
        EditOp.ADJUST: "ADJUST · điều chỉnh số tiền phân bổ theo chứng cứ hợp lệ",
        EditOp.REPLACE: "REPLACE · đổi nguồn thanh toán bằng chứng cứ hợp lệ",
        EditOp.REMOVE: "REMOVE · loại bỏ phân bổ trùng hoặc không hợp lệ",
        EditOp.DEFER: "DEFER · chuyển đơn chưa đủ chứng cứ sang chờ người kiểm tra",
        EditOp.SPLIT: "SPLIT · tách nhóm an toàn để hoàn tất một phần",
    }
    chosen_index = len(candidates)
    candidates.append(
        RepairCandidateSummary(
            label=op_label_map.get(primary_op, f"{primary_op.value} · phương án Z3 tối ưu"),
            op=primary_op,
            edits=list(chosen_edits),
            orders_fully_paid=paid_count,
            total_target_orders=total_orders,
            feasible=True,
            selected=True,
            rejection_reason=None,
        )
    )
    return candidates, chosen_index


__all__ = ["summarize_candidates"]
