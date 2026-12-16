"""Plan-level cumulative record, gross allocation amount, and operation budgets."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from dataguard.core.plan import Action, ActionKind, Plan, WriteToolName
from dataguard.core.policy_model import CumulativeBudget
from dataguard.core.simulation import RowChange, RowChangeOp
from dataguard.core.violation import EditOp, Violation, ViolationCode, ViolationStage

_BUDGET_REPAIR_OPS: list[EditOp] = [EditOp.SPLIT, EditOp.REMOVE, EditOp.ADJUST]


def extract_action_record_keys(action: Action) -> set[str]:
    """Extract canonical domain record keys directly touched by a Plan Action."""
    keys: set[str] = set()
    args = action.args
    order_id = args.get("order_id")
    if isinstance(order_id, str) and order_id:
        keys.add(f"orders:{order_id}")
    payment_id = args.get("payment_id")
    if isinstance(payment_id, str) and payment_id:
        keys.add(f"payments:{payment_id}")
    source_record_id = args.get("source_record_id")
    if isinstance(source_record_id, str) and source_record_id:
        keys.add(f"source_records:{source_record_id}")
    return keys


class CumulativeBudgetTracker:
    """Tracks distinct affected records, gross allocation VND, and operations across a whole plan.

    Never resets between actions during plan checking, sandbox simulation, or real commit.
    Cumulative limits cannot be relaxed by EPCR repair.
    """

    def __init__(self, budgets: CumulativeBudget) -> None:
        self._budgets = budgets
        self.operation_count: int = 0
        self.gross_allocation_vnd: int = 0
        self.affected_record_keys: set[str] = set()
        self._counted_action_ids: set[str] = set()

    @property
    def budgets(self) -> CumulativeBudget:
        return self._budgets

    def _evaluate_thresholds(self, *, action_id: str | None = None) -> list[Violation]:
        violations: list[Violation] = []
        if self.operation_count > self._budgets.max_operations:
            excess = self.operation_count - self._budgets.max_operations
            violations.append(
                Violation(
                    code=ViolationCode.BUDGET_EXCEEDED,
                    stage=ViolationStage.POLICY,
                    action_id=action_id,
                    rule_id="BUDGET_MAX_OPERATIONS",
                    magnitude=excess,
                    repairable=True,
                    allowed_repair_ops=list(_BUDGET_REPAIR_OPS),
                    sanitized_detail=(
                        f"Cumulative operations ({self.operation_count}) exceed plan limit "
                        f"({self._budgets.max_operations})."
                    ),
                )
            )

        if self.gross_allocation_vnd > self._budgets.max_gross_allocation_vnd:
            excess = self.gross_allocation_vnd - self._budgets.max_gross_allocation_vnd
            violations.append(
                Violation(
                    code=ViolationCode.BUDGET_EXCEEDED,
                    stage=ViolationStage.POLICY,
                    action_id=action_id,
                    rule_id="BUDGET_MAX_GROSS_ALLOCATION_VND",
                    magnitude=excess,
                    repairable=True,
                    allowed_repair_ops=list(_BUDGET_REPAIR_OPS),
                    sanitized_detail=(
                        f"Cumulative gross allocation ({self.gross_allocation_vnd} VND) exceeds "
                        f"plan budget ({self._budgets.max_gross_allocation_vnd} VND)."
                    ),
                )
            )

        distinct_records = len(self.affected_record_keys)
        if distinct_records > self._budgets.max_affected_records:
            excess = distinct_records - self._budgets.max_affected_records
            violations.append(
                Violation(
                    code=ViolationCode.BUDGET_EXCEEDED,
                    stage=ViolationStage.POLICY,
                    action_id=action_id,
                    rule_id="BUDGET_MAX_AFFECTED_RECORDS",
                    magnitude=excess,
                    repairable=True,
                    allowed_repair_ops=list(_BUDGET_REPAIR_OPS),
                    sanitized_detail=(
                        f"Cumulative affected records ({distinct_records}) exceed plan limit "
                        f"({self._budgets.max_affected_records})."
                    ),
                )
            )
        return violations

    def record_plan_action(
        self,
        action: Action,
        *,
        induced_keys: Iterable[str] = (),
    ) -> list[Violation]:
        """Accumulate a planned write Action (idempotent per action_id) and check budgets."""
        if action.kind == ActionKind.WRITE and action.action_id not in self._counted_action_ids:
            self._counted_action_ids.add(action.action_id)
            self.operation_count += 1
            if action.tool == WriteToolName.ALLOCATE_PAYMENT.value:
                self.gross_allocation_vnd += int(action.args.get("amount_vnd", 0))
            self.affected_record_keys.update(extract_action_record_keys(action))

        for key in induced_keys:
            if key:
                self.affected_record_keys.add(key)

        return self._evaluate_thresholds(action_id=action.action_id)

    def record_row_changes(
        self,
        row_changes: Sequence[RowChange],
        *,
        action_id: str | None = None,
        count_untracked_allocations: bool = False,
    ) -> list[Violation]:
        """Accumulate runtime RowChange entries (direct and induced) and check cumulative limits."""
        for change in row_changes:
            self.affected_record_keys.add(f"{change.table}:{change.pk}")
            if (
                count_untracked_allocations
                and change.table == "payment_allocations"
                and change.op == RowChangeOp.INSERT
                and (change.action_id is None or change.action_id not in self._counted_action_ids)
                and isinstance(change.after, dict)
            ):
                raw_amt = change.after.get("amount_vnd")
                if isinstance(raw_amt, int) and not isinstance(raw_amt, bool) and raw_amt > 0:
                    self.gross_allocation_vnd += raw_amt

        return self._evaluate_thresholds(action_id=action_id)

    def evaluate_whole_plan(
        self,
        plan: Plan,
        *,
        row_changes: Sequence[RowChange] = (),
    ) -> list[Violation]:
        """Accumulate every action in topological order plus observed runtime diff rows."""
        violations: list[Violation] = []
        for action in plan.topological_order():
            violations.extend(self.record_plan_action(action))
        if row_changes:
            violations.extend(
                self.record_row_changes(row_changes, count_untracked_allocations=True)
            )
        return violations


def snapshot_budget_metrics(tracker: CumulativeBudgetTracker) -> dict[str, Any]:
    """Return a scope-safe summary dict of cumulative budget metrics for audit payloads."""
    return {
        "operation_count": tracker.operation_count,
        "gross_allocation_vnd": tracker.gross_allocation_vnd,
        "distinct_affected_records": len(tracker.affected_record_keys),
    }
