"""Five mandatory EPCR repair operators: REMOVE, REPLACE, ADJUST, DEFER, SPLIT (README §2.3)."""

from __future__ import annotations

from dataguard.core.plan import Action, ActionKind, PlanEdit, WriteToolName
from dataguard.core.violation import EditOp


def build_remove_edit(
    action: Action, *, reason: str = "Removed invalid or redundant action"
) -> PlanEdit:
    """REMOVE: drop an invalid or unneeded action node."""
    return PlanEdit(
        op=EditOp.REMOVE,
        target_action_id=action.action_id,
        replacement_actions=[],
        evidence_ids=[],
        reason=reason,
        cost=2,
    )


def build_adjust_edit(
    action: Action,
    *,
    new_amount_vnd: int,
    evidence_ids: list[str],
    reason: str = "Adjusted amount_vnd to match verified evidence and balance",
) -> PlanEdit:
    """ADJUST: modify typed numeric argument within eligible evidence bounds."""
    updated = Action.model_validate(
        {
            **action.model_dump(),
            "args": {**action.args, "amount_vnd": new_amount_vnd},
            "evidence_ids": list(evidence_ids),
        }
    )
    return PlanEdit(
        op=EditOp.ADJUST,
        target_action_id=action.action_id,
        replacement_actions=[updated],
        evidence_ids=list(evidence_ids),
        reason=reason,
        cost=1,
    )


def build_replace_edit(
    action: Action,
    *,
    new_payment_id: str,
    new_amount_vnd: int,
    evidence_ids: list[str],
    reason: str = "Replaced payment source with eligible verified payment",
) -> PlanEdit:
    """REPLACE: switch entity/tool to an authorized evidence-backed alternative."""
    updated = Action.model_validate(
        {
            **action.model_dump(),
            "args": {
                **action.args,
                "payment_id": new_payment_id,
                "amount_vnd": new_amount_vnd,
            },
            "evidence_ids": list(evidence_ids),
        }
    )
    return PlanEdit(
        op=EditOp.REPLACE,
        target_action_id=action.action_id,
        replacement_actions=[updated],
        evidence_ids=list(evidence_ids),
        reason=reason,
        cost=2,
    )


def build_defer_edit(
    action: Action,
    *,
    reason_code: str = "DEFERRED_FOR_MANUAL_REVIEW",
    reason: str = "Deferred unresolved optional order to manual review without marking Paid",
) -> PlanEdit:
    """DEFER: convert an unresolved optional action into a WAITING_HUMAN review escalation."""
    order_id = action.args.get("order_id")
    payment_id = action.args.get("payment_id")
    review_args: dict[str, str] = {"reason_code": reason_code}
    if order_id:
        review_args["order_id"] = str(order_id)
    elif payment_id:
        review_args["payment_id"] = str(payment_id)
    deferred_action = Action(
        action_id=f"{action.action_id}_defer_review",
        tool=WriteToolName.CREATE_REVIEW_CASE.value,
        kind=ActionKind.WRITE,
        args=review_args,
        depends_on=[],
        evidence_ids=[],
        goal_ids=list(action.goal_ids),
        optional=True,
        rationale=reason,
    )
    return PlanEdit(
        op=EditOp.DEFER,
        target_action_id=action.action_id,
        replacement_actions=[deferred_action],
        evidence_ids=[],
        reason=reason,
        cost=3,
    )


def build_split_edit(
    action: Action,
    *,
    reason: str = "Split out impacted independent component to commit verified subset safely",
) -> PlanEdit:
    """SPLIT: isolate an impacted independent component so safe components can proceed."""
    return PlanEdit(
        op=EditOp.SPLIT,
        target_action_id=action.action_id,
        replacement_actions=[],
        evidence_ids=[],
        reason=reason,
        cost=3,
    )


ALL_REPAIR_OPERATORS: tuple[EditOp, ...] = (
    EditOp.REMOVE,
    EditOp.REPLACE,
    EditOp.ADJUST,
    EditOp.DEFER,
    EditOp.SPLIT,
)

__all__ = [
    "ALL_REPAIR_OPERATORS",
    "build_adjust_edit",
    "build_defer_edit",
    "build_remove_edit",
    "build_replace_edit",
    "build_split_edit",
]
