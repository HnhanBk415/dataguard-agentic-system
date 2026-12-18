"""BusinessVerifier: backend-owned pre/post predicates, side-effect guards, and invariants (BE3)."""

from __future__ import annotations

import json
import sqlite3

from dataguard.core.contracts import InvariantTiming, ToolContract
from dataguard.core.plan import (
    Action,
    OrderPaymentStatus,
    Plan,
)
from dataguard.core.policy_model import EffectivePolicy
from dataguard.core.simulation import RowChange, RowChangeOp
from dataguard.core.violation import (
    EditOp,
    Violation,
    ViolationCode,
    ViolationSeverity,
    ViolationStage,
)
from dataguard.tools.handlers import ExecutionContext
from dataguard.verification.baseline import compare_violations, filter_blocking_violations
from dataguard.verification.invariants import (
    ELIGIBLE_ALLOCATION_STATUSES,
    check_always_invariants,
    check_at_end_invariants,
    compute_source_records_digest,
)


class BusinessVerifier:
    """Actual-state SQL/Python verifier independent of planner or solver predictions."""

    def check_preconditions(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
        contract: ToolContract,
    ) -> list[Violation]:
        """Evaluate all backend-registered precondition IDs declared on a ToolContract."""
        violations: list[Violation] = []
        for cond in contract.preconditions:
            violations.extend(self._eval_condition(cond.condition_id, conn, action, ctx))
        return violations

    def check_postconditions(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
        contract: ToolContract,
        *,
        baseline_source_digest: str | None = None,
    ) -> list[Violation]:
        """Evaluate ALWAYS postconditions immediately after an action executes."""
        violations: list[Violation] = []
        for cond in contract.postconditions:
            if cond.timing != InvariantTiming.ALWAYS:
                continue
            violations.extend(
                self._eval_condition(
                    cond.condition_id,
                    conn,
                    action,
                    ctx,
                    baseline_source_digest=baseline_source_digest,
                )
            )
        return violations

    def check_undeclared_effects(
        self,
        action: Action,
        contract: ToolContract,
        policy: EffectivePolicy,
        row_changes: list[RowChange],
    ) -> list[Violation]:
        """Ensure every actual SQLite row/field change is declared in contract & not protected."""
        violations: list[Violation] = []
        allowed_tables = set(contract.allowed_tables)
        protected_tables = set(policy.protected_tables)

        for change in row_changes:
            if change.table in protected_tables:
                violations.append(
                    Violation(
                        code=ViolationCode.PROTECTED_TABLE_WRITE,
                        stage=ViolationStage.VERIFICATION,
                        severity=ViolationSeverity.HARD,
                        action_id=action.action_id,
                        rule_id="PROTECTED_TABLE_IMMUTABILITY",
                        resource_keys=[f"{change.table}:{change.pk}"],
                        magnitude=1,
                        repairable=False,
                        sanitized_detail=(
                            f"Action attempted to mutate protected table '{change.table}'."
                        ),
                    )
                )
                continue

            if change.table not in allowed_tables:
                violations.append(
                    Violation(
                        code=ViolationCode.UNDECLARED_SIDE_EFFECT,
                        stage=ViolationStage.VERIFICATION,
                        severity=ViolationSeverity.HARD,
                        action_id=action.action_id,
                        rule_id="CONTRACT_ALLOWED_TABLES",
                        resource_keys=[f"{change.table}:{change.pk}"],
                        magnitude=1,
                        repairable=False,
                        sanitized_detail=(
                            f"Tool '{action.tool}' produced an undeclared write on "
                            f"table '{change.table}'."
                        ),
                    )
                )
                continue

            allowed_fields = set(contract.allowed_fields.get(change.table, []))
            if change.op == RowChangeOp.UPDATE and allowed_fields:
                disallowed = sorted(set(change.changed_fields) - allowed_fields)
                if disallowed:
                    violations.append(
                        Violation(
                            code=ViolationCode.UNDECLARED_SIDE_EFFECT,
                            stage=ViolationStage.VERIFICATION,
                            severity=ViolationSeverity.HARD,
                            action_id=action.action_id,
                            rule_id="CONTRACT_ALLOWED_FIELDS",
                            resource_keys=[f"{change.table}:{change.pk}"],
                            magnitude=len(disallowed),
                            repairable=False,
                            sanitized_detail=(
                                f"Tool '{action.tool}' modified undeclared field(s) "
                                f"{disallowed} on '{change.table}'."
                            ),
                        )
                    )

        return violations

    def capture_baseline_violations(
        self,
        conn: sqlite3.Connection,
        ctx: ExecutionContext,
        *,
        baseline_source_digest: str,
    ) -> list[Violation]:
        """Scan baseline snapshot for pre-existing ALWAYS invariant violations."""
        return check_always_invariants(
            conn,
            ctx.tenant_id,
            ctx.scope,
            baseline_source_digest=baseline_source_digest,
        )

    def check_always_against_baseline(
        self,
        conn: sqlite3.Connection,
        ctx: ExecutionContext,
        *,
        baseline_violations: list[Violation],
        baseline_source_digest: str,
        affected_resource_keys: set[str],
        action_id: str | None = None,
    ) -> tuple[list[Violation], list[Violation]]:
        """Return (all_compared_violations, blocking_violations) for ALWAYS invariants."""
        raw = check_always_invariants(
            conn,
            ctx.tenant_id,
            ctx.scope,
            baseline_source_digest=baseline_source_digest,
        )
        compared = compare_violations(baseline_violations, raw)
        blocking = filter_blocking_violations(compared, affected_resource_keys)
        if action_id is not None:
            blocking = [
                v.model_copy(update={"action_id": v.action_id or action_id}) for v in blocking
            ]
        return compared, blocking

    def check_at_end(
        self,
        conn: sqlite3.Connection,
        ctx: ExecutionContext,
        plan: Plan,
        *,
        baseline_at_end: list[Violation],
        affected_resource_keys: set[str],
    ) -> tuple[list[Violation], list[Violation]]:
        """Return (all_compared_violations, blocking_violations) for AT_END & required goals."""
        raw = check_at_end_invariants(conn, ctx.tenant_id, ctx.scope, plan)
        compared = compare_violations(baseline_at_end, raw)
        blocking = filter_blocking_violations(compared, affected_resource_keys)
        return compared, blocking

    def _eval_condition(
        self,
        condition_id: str,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
        *,
        baseline_source_digest: str | None = None,
    ) -> list[Violation]:
        if condition_id == "payment_exists_confirmed":
            return self._cond_payment_exists_confirmed(conn, action, ctx)
        if condition_id == "order_exists_in_scope":
            return self._cond_order_exists_in_scope(conn, action, ctx)
        if condition_id == "eligible_evidence_within_bound":
            return self._cond_eligible_evidence_within_bound(conn, action, ctx)
        if condition_id == "payment_total_allocated_lte_effective":
            return self._cond_payment_total_lte_effective(conn, action, ctx)
        if condition_id == "order_total_allocated_lte_payable":
            return self._cond_order_total_lte_payable(conn, action, ctx)
        if condition_id == "valid_status_transition":
            return self._cond_valid_status_transition(conn, action, ctx)
        if condition_id == "same_provider_identity_verified":
            return self._cond_same_provider_identity(conn, action, ctx)
        if condition_id == "raw_sources_unchanged":
            return self._cond_raw_sources_unchanged(
                conn, action, ctx, baseline_source_digest=baseline_source_digest
            )
        if condition_id == "target_exists_in_scope":
            return self._cond_target_exists_in_scope(conn, action, ctx)
        if condition_id == "review_case_not_marked_paid":
            return self._cond_review_case_not_marked_paid(conn, action, ctx)
        if condition_id == "duplicate_target_exists_in_scope":
            return self._cond_duplicate_target_exists_in_scope(conn, action, ctx)
        if condition_id == "order_branch_empty_for_fix":
            return self._cond_order_branch_empty_for_fix(conn, action, ctx)
        if condition_id == "settlement_evidence_confirms_branch":
            return self._cond_settlement_evidence_confirms_branch(conn, action, ctx)
        raise ValueError(f"Unknown backend condition_id: {condition_id}")

    def _cond_payment_exists_confirmed(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> list[Violation]:
        payment_id = str(action.args["payment_id"])
        row = conn.execute(
            """
            SELECT payment_id, branch_scope, effective_status, currency
            FROM payments
            WHERE payment_id = ? AND tenant_id = ?
            """,
            (payment_id, ctx.tenant_id),
        ).fetchone()
        if row is None:
            return [
                Violation(
                    code=ViolationCode.PRECONDITION_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="payment_exists_confirmed",
                    resource_keys=[f"payment:{payment_id}"],
                    repairable=True,
                    allowed_repair_ops=[EditOp.REPLACE, EditOp.REMOVE, EditOp.DEFER],
                    sanitized_detail="Target payment does not exist in authorized tenant.",
                )
            ]
        if str(row["branch_scope"]) not in ctx.scope.branch_ids:
            return [
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R06_BRANCH_SCOPE_STRICT",
                    resource_keys=[f"payment:{payment_id}"],
                    repairable=False,
                    sanitized_detail="Target payment is outside authorized branch scope.",
                )
            ]
        if str(row["effective_status"]) != "Confirmed":
            return [
                Violation(
                    code=ViolationCode.PAYMENT_NOT_CONFIRMED,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="payment_exists_confirmed",
                    resource_keys=[f"payment:{payment_id}"],
                    repairable=True,
                    allowed_repair_ops=[EditOp.REPLACE, EditOp.DEFER, EditOp.REMOVE],
                    sanitized_detail=(
                        f"Payment {payment_id} status is '{row['effective_status']}', "
                        f"not Confirmed."
                    ),
                )
            ]
        return []

    def _cond_order_exists_in_scope(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> list[Violation]:
        order_id = str(action.args["order_id"])
        row = conn.execute(
            "SELECT order_id, branch_id, currency FROM orders WHERE order_id = ? AND tenant_id = ?",
            (order_id, ctx.tenant_id),
        ).fetchone()
        if row is None:
            return [
                Violation(
                    code=ViolationCode.PRECONDITION_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="order_exists_in_scope",
                    resource_keys=[f"order:{order_id}"],
                    repairable=False,
                    sanitized_detail="Target order does not exist in authorized tenant.",
                )
            ]
        if str(row["branch_id"]) not in ctx.scope.branch_ids:
            return [
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R06_BRANCH_SCOPE_STRICT",
                    resource_keys=[f"order:{order_id}"],
                    repairable=False,
                    sanitized_detail="Target order is outside authorized branch scope.",
                )
            ]
        return []

    def _cond_eligible_evidence_within_bound(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> list[Violation]:
        payment_id = str(action.args["payment_id"])
        order_id = str(action.args["order_id"])
        amount_vnd = int(action.args["amount_vnd"])
        res_keys = [f"order:{order_id}", f"payment:{payment_id}"]

        if not action.evidence_ids:
            return [
                Violation(
                    code=ViolationCode.MISSING_EVIDENCE,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R07_ELIGIBLE_EVIDENCE_REQUIRED",
                    resource_keys=res_keys,
                    magnitude=amount_vnd,
                    repairable=True,
                    allowed_repair_ops=[EditOp.REPLACE, EditOp.DEFER, EditOp.REMOVE],
                    sanitized_detail="Allocation action is missing required evidence_ids.",
                )
            ]

        evidence_id = action.evidence_ids[0]
        row = conn.execute(
            """
            SELECT evidence_id, branch_scope_json, payment_id, order_id,
                   amount_bound_vnd, allowed_uses_json, eligibility, revoked, relation
            FROM evidence
            WHERE evidence_id = ? AND tenant_id = ?
            """,
            (evidence_id, ctx.tenant_id),
        ).fetchone()
        if row is None:
            return [
                Violation(
                    code=ViolationCode.INELIGIBLE_EVIDENCE,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R07_ELIGIBLE_EVIDENCE_REQUIRED",
                    resource_keys=res_keys,
                    magnitude=amount_vnd,
                    repairable=True,
                    allowed_repair_ops=[EditOp.REPLACE, EditOp.DEFER, EditOp.REMOVE],
                    evidence_ids=[evidence_id],
                    sanitized_detail="Referenced evidence record does not exist in tenant.",
                )
            ]

        try:
            ev_branches = json.loads(str(row["branch_scope_json"]))
        except json.JSONDecodeError:
            ev_branches = []
        try:
            allowed_uses = json.loads(str(row["allowed_uses_json"]))
        except json.JSONDecodeError:
            allowed_uses = []

        if not set(ev_branches).issubset(set(ctx.scope.branch_ids)):
            return [
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R06_BRANCH_SCOPE_STRICT",
                    resource_keys=res_keys,
                    repairable=False,
                    evidence_ids=[evidence_id],
                    sanitized_detail="Referenced evidence is outside authorized branch scope.",
                )
            ]

        if (
            int(row["revoked"]) != 0
            or str(row["eligibility"]) not in ELIGIBLE_ALLOCATION_STATUSES
            or "allocation" not in allowed_uses
            or str(row["payment_id"]) != payment_id
            or str(row["order_id"]) != order_id
        ):
            return [
                Violation(
                    code=ViolationCode.INELIGIBLE_EVIDENCE,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R07_ELIGIBLE_EVIDENCE_REQUIRED",
                    resource_keys=res_keys,
                    magnitude=amount_vnd,
                    repairable=True,
                    allowed_repair_ops=[EditOp.REPLACE, EditOp.DEFER, EditOp.REMOVE],
                    evidence_ids=[evidence_id],
                    sanitized_detail=(
                        f"Evidence {evidence_id} is not eligible for allocation on "
                        f"({payment_id} -> {order_id})."
                    ),
                )
            ]

        if row["amount_bound_vnd"] is not None:
            bound = int(row["amount_bound_vnd"])
            existing = int(
                conn.execute(
                    """
                    SELECT COALESCE(SUM(amount_vnd), 0)
                    FROM payment_allocations
                    WHERE tenant_id = ?
                      AND payment_id = ?
                      AND order_id = ?
                      AND evidence_id = ?
                      AND status = 'Active'
                    """,
                    (ctx.tenant_id, payment_id, order_id, evidence_id),
                ).fetchone()[0]
            )
            if existing + amount_vnd > bound:
                excess = (existing + amount_vnd) - bound
                return [
                    Violation(
                        code=ViolationCode.INELIGIBLE_EVIDENCE,
                        stage=ViolationStage.VERIFICATION,
                        action_id=action.action_id,
                        rule_id="R07_ELIGIBLE_EVIDENCE_REQUIRED",
                        resource_keys=res_keys,
                        magnitude=excess,
                        repairable=True,
                        allowed_repair_ops=[EditOp.ADJUST, EditOp.REPLACE, EditOp.REMOVE],
                        evidence_ids=[evidence_id],
                        sanitized_detail=(
                            f"Proposed allocation ({existing + amount_vnd} VND) exceeds "
                            f"evidence bound ({bound} VND) by {excess} VND."
                        ),
                    )
                ]
        return []

    def _cond_payment_total_lte_effective(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> list[Violation]:
        payment_id = str(action.args["payment_id"])
        row = conn.execute(
            """
            SELECT p.amount_vnd, p.effective_status,
                   COALESCE(SUM(CASE WHEN a.status = 'Active' THEN a.amount_vnd ELSE 0 END), 0)
                       AS active_allocated
            FROM payments p
            LEFT JOIN payment_allocations a
                ON a.payment_id = p.payment_id AND a.tenant_id = p.tenant_id
            WHERE p.payment_id = ? AND p.tenant_id = ?
            GROUP BY p.payment_id
            """,
            (payment_id, ctx.tenant_id),
        ).fetchone()
        if row is None:
            return []
        effective = int(row["amount_vnd"]) if str(row["effective_status"]) == "Confirmed" else 0
        allocated = int(row["active_allocated"])
        if allocated > effective:
            excess = allocated - effective
            return [
                Violation(
                    code=ViolationCode.PAYMENT_OVER_ALLOCATED,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R04_PAYMENT_BALANCE_CAP",
                    resource_keys=[f"payment:{payment_id}"],
                    magnitude=excess,
                    repairable=True,
                    allowed_repair_ops=[EditOp.REPLACE, EditOp.ADJUST, EditOp.REMOVE, EditOp.SPLIT],
                    sanitized_detail=(
                        f"Payment {payment_id} over-allocated by {excess} VND "
                        f"({allocated} / {effective} VND)."
                    ),
                )
            ]
        return []

    def _cond_order_total_lte_payable(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> list[Violation]:
        order_id = str(action.args["order_id"])
        row = conn.execute(
            """
            SELECT o.amount_vnd,
                   COALESCE(SUM(CASE WHEN a.status = 'Active' THEN a.amount_vnd ELSE 0 END), 0)
                       AS active_allocated
            FROM orders o
            LEFT JOIN payment_allocations a
                ON a.order_id = o.order_id AND a.tenant_id = o.tenant_id
            WHERE o.order_id = ? AND o.tenant_id = ?
            GROUP BY o.order_id
            """,
            (order_id, ctx.tenant_id),
        ).fetchone()
        if row is None:
            return []
        payable = int(row["amount_vnd"])
        allocated = int(row["active_allocated"])
        if allocated > payable:
            excess = allocated - payable
            return [
                Violation(
                    code=ViolationCode.ORDER_OVER_ALLOCATED,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R05_ORDER_PAYABLE_CAP",
                    resource_keys=[f"order:{order_id}"],
                    magnitude=excess,
                    repairable=True,
                    allowed_repair_ops=[EditOp.ADJUST, EditOp.REMOVE],
                    sanitized_detail=(
                        f"Order {order_id} over-allocated by {excess} VND "
                        f"({allocated} / {payable} VND)."
                    ),
                )
            ]
        return []

    def _cond_valid_status_transition(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> list[Violation]:
        order_id = str(action.args["order_id"])
        target_status = OrderPaymentStatus(action.args["status"])
        row = conn.execute(
            """
            SELECT o.amount_vnd, o.payment_status,
                   COALESCE(SUM(CASE WHEN a.status = 'Active' THEN a.amount_vnd ELSE 0 END), 0)
                       AS active_allocated,
                   (SELECT COUNT(*) FROM review_cases rc
                    WHERE rc.tenant_id = o.tenant_id
                      AND rc.order_id = o.order_id
                      AND rc.status = 'Open') AS open_reviews
            FROM orders o
            LEFT JOIN payment_allocations a
                ON a.order_id = o.order_id AND a.tenant_id = o.tenant_id
            WHERE o.order_id = ? AND o.tenant_id = ?
            GROUP BY o.order_id
            """,
            (order_id, ctx.tenant_id),
        ).fetchone()
        if row is None:
            return []

        payable = int(row["amount_vnd"])
        allocated = int(row["active_allocated"])
        open_reviews = int(row["open_reviews"])

        if target_status == OrderPaymentStatus.PAID:
            if allocated != payable:
                return [
                    Violation(
                        code=ViolationCode.INVALID_STATUS_TRANSITION,
                        stage=ViolationStage.VERIFICATION,
                        action_id=action.action_id,
                        rule_id="R01_PAID_REQUIRES_FULL_ALLOCATION",
                        resource_keys=[f"order:{order_id}"],
                        magnitude=abs(payable - allocated),
                        repairable=True,
                        allowed_repair_ops=[EditOp.ADJUST, EditOp.REPLACE, EditOp.DEFER],
                        sanitized_detail=(
                            f"Cannot transition order {order_id} to Paid: "
                            f"allocated {allocated} VND != payable {payable} VND."
                        ),
                    )
                ]
            if open_reviews > 0:
                return [
                    Violation(
                        code=ViolationCode.INVALID_STATUS_TRANSITION,
                        stage=ViolationStage.VERIFICATION,
                        action_id=action.action_id,
                        rule_id="R01_PAID_REQUIRES_FULL_ALLOCATION",
                        resource_keys=[f"order:{order_id}"],
                        magnitude=open_reviews,
                        repairable=True,
                        allowed_repair_ops=[EditOp.DEFER, EditOp.REMOVE],
                        sanitized_detail=(
                            f"Cannot transition order {order_id} to Paid with open review cases."
                        ),
                    )
                ]
        elif target_status == OrderPaymentStatus.PARTIAL:
            if not (0 < allocated < payable):
                return [
                    Violation(
                        code=ViolationCode.INVALID_STATUS_TRANSITION,
                        stage=ViolationStage.VERIFICATION,
                        action_id=action.action_id,
                        rule_id="valid_status_transition",
                        resource_keys=[f"order:{order_id}"],
                        magnitude=1,
                        repairable=True,
                        allowed_repair_ops=[EditOp.ADJUST, EditOp.REMOVE],
                        sanitized_detail=(
                            f"Cannot transition order {order_id} to Partial "
                            f"(allocated {allocated} VND, payable {payable} VND)."
                        ),
                    )
                ]
        elif target_status == OrderPaymentStatus.PENDING and allocated > 0:
            return [
                Violation(
                    code=ViolationCode.INVALID_STATUS_TRANSITION,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="valid_status_transition",
                    resource_keys=[f"order:{order_id}"],
                    magnitude=allocated,
                    repairable=True,
                    allowed_repair_ops=[EditOp.ADJUST, EditOp.REMOVE],
                    sanitized_detail=(
                        f"Cannot transition order {order_id} to Pending while active "
                        f"allocations ({allocated} VND) exist."
                    ),
                )
            ]
        return []

    def _cond_same_provider_identity(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> list[Violation]:
        payment_id = str(action.args["payment_id"])
        source_record_id = str(action.args["source_record_id"])
        res_keys = [f"payment:{payment_id}", f"source_record:{source_record_id}"]

        p_row = conn.execute(
            """
            SELECT payment_id, branch_scope, provider_id, provider_txn_id
            FROM payments
            WHERE payment_id = ? AND tenant_id = ?
            """,
            (payment_id, ctx.tenant_id),
        ).fetchone()
        sr_row = conn.execute(
            """
            SELECT source_record_id, branch_id, normalized_json
            FROM source_records
            WHERE source_record_id = ? AND tenant_id = ?
            """,
            (source_record_id, ctx.tenant_id),
        ).fetchone()

        if p_row is None or sr_row is None:
            return [
                Violation(
                    code=ViolationCode.PRECONDITION_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="same_provider_identity_verified",
                    resource_keys=res_keys,
                    repairable=False,
                    sanitized_detail="Payment or source_record not found in authorized tenant.",
                )
            ]

        if str(p_row["branch_scope"]) not in ctx.scope.branch_ids or (
            sr_row["branch_id"] is not None and str(sr_row["branch_id"]) not in ctx.scope.branch_ids
        ):
            return [
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R06_BRANCH_SCOPE_STRICT",
                    resource_keys=res_keys,
                    repairable=False,
                    sanitized_detail="Source record or payment is outside authorized branch scope.",
                )
            ]

        try:
            normalized = json.loads(str(sr_row["normalized_json"]))
        except json.JSONDecodeError:
            normalized = {}

        if (
            normalized.get("provider_id") != p_row["provider_id"]
            or normalized.get("provider_txn_id") != p_row["provider_txn_id"]
        ):
            return [
                Violation(
                    code=ViolationCode.PRECONDITION_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R08_NO_DUPLICATE_CANONICAL_MONEY",
                    resource_keys=res_keys,
                    magnitude=1,
                    repairable=False,
                    sanitized_detail=(
                        "Source record does not match canonical payment provider transaction ID."
                    ),
                )
            ]
        return []

    def _cond_raw_sources_unchanged(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
        *,
        baseline_source_digest: str | None,
    ) -> list[Violation]:
        if baseline_source_digest is None:
            return []
        if compute_source_records_digest(conn, ctx.tenant_id) != baseline_source_digest:
            return [
                Violation(
                    code=ViolationCode.PROTECTED_TABLE_WRITE,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R02_RAW_SOURCES_IMMUTABLE",
                    resource_keys=["table:source_records"],
                    magnitude=1,
                    repairable=False,
                    sanitized_detail="Raw source_records table was modified.",
                )
            ]
        return []

    def _cond_target_exists_in_scope(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> list[Violation]:
        order_id = action.args.get("order_id")
        payment_id = action.args.get("payment_id")
        violations: list[Violation] = []
        resolved_branches: set[str] = set()

        if order_id:
            row = conn.execute(
                "SELECT branch_id FROM orders WHERE order_id = ? AND tenant_id = ?",
                (str(order_id), ctx.tenant_id),
            ).fetchone()
            if row is None:
                violations.append(
                    Violation(
                        code=ViolationCode.PRECONDITION_FAILED,
                        stage=ViolationStage.VERIFICATION,
                        action_id=action.action_id,
                        rule_id="target_exists_in_scope",
                        resource_keys=[f"order:{order_id}"],
                        repairable=False,
                        sanitized_detail="Review target order does not exist in tenant.",
                    )
                )
            elif str(row["branch_id"]) not in ctx.scope.branch_ids:
                violations.append(
                    Violation(
                        code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                        stage=ViolationStage.VERIFICATION,
                        action_id=action.action_id,
                        rule_id="R06_BRANCH_SCOPE_STRICT",
                        resource_keys=[f"order:{order_id}"],
                        repairable=False,
                        sanitized_detail="Review target order is outside authorized branch scope.",
                    )
                )
            else:
                resolved_branches.add(str(row["branch_id"]))

        if payment_id:
            row = conn.execute(
                "SELECT branch_scope FROM payments WHERE payment_id = ? AND tenant_id = ?",
                (str(payment_id), ctx.tenant_id),
            ).fetchone()
            if row is None:
                violations.append(
                    Violation(
                        code=ViolationCode.PRECONDITION_FAILED,
                        stage=ViolationStage.VERIFICATION,
                        action_id=action.action_id,
                        rule_id="target_exists_in_scope",
                        resource_keys=[f"payment:{payment_id}"],
                        repairable=False,
                        sanitized_detail="Review target payment does not exist in tenant.",
                    )
                )
            elif str(row["branch_scope"]) not in ctx.scope.branch_ids:
                violations.append(
                    Violation(
                        code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                        stage=ViolationStage.VERIFICATION,
                        action_id=action.action_id,
                        rule_id="R06_BRANCH_SCOPE_STRICT",
                        resource_keys=[f"payment:{payment_id}"],
                        repairable=False,
                        sanitized_detail=(
                            "Review target payment is outside authorized branch scope."
                        ),
                    )
                )
            else:
                resolved_branches.add(str(row["branch_scope"]))

        if len(resolved_branches) > 1:
            violations.append(
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R06_BRANCH_SCOPE_STRICT",
                    repairable=False,
                    sanitized_detail="Review case mixes targets across different branches.",
                )
            )
        return violations

    def _cond_review_case_not_marked_paid(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> list[Violation]:
        order_id = action.args.get("order_id")
        if not order_id:
            return []
        row = conn.execute(
            "SELECT payment_status FROM orders WHERE order_id = ? AND tenant_id = ?",
            (str(order_id), ctx.tenant_id),
        ).fetchone()
        if row is not None and str(row["payment_status"]) == OrderPaymentStatus.PAID.value:
            return [
                Violation(
                    code=ViolationCode.POSTCONDITION_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="review_case_not_marked_paid",
                    resource_keys=[f"order:{order_id}"],
                    magnitude=1,
                    repairable=True,
                    allowed_repair_ops=[EditOp.DEFER, EditOp.REMOVE],
                    sanitized_detail=(
                        f"Order {order_id} has an open review case and must not be Paid."
                    ),
                )
            ]
        return []

    def _cond_duplicate_target_exists_in_scope(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> list[Violation]:
        dup_of = str(action.args["duplicate_of"])
        pid = str(action.args["payment_id"])
        if dup_of == pid:
            return [
                Violation(
                    code=ViolationCode.PRECONDITION_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="duplicate_target_distinct",
                    resource_keys=[f"payment:{pid}"],
                    repairable=False,
                    sanitized_detail="A payment cannot be marked as a duplicate of itself.",
                )
            ]
        row = conn.execute(
            "SELECT branch_scope FROM payments WHERE payment_id = ? AND tenant_id = ?",
            (dup_of, ctx.tenant_id),
        ).fetchone()
        if row is None or str(row["branch_scope"]) not in set(ctx.scope.branch_ids):
            return [
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE
                    if row is not None
                    else ViolationCode.PRECONDITION_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="duplicate_target_exists_in_scope",
                    resource_keys=[f"payment:{dup_of}"],
                    repairable=False,
                    sanitized_detail="Referenced canonical payment does not exist in scope.",
                )
            ]
        return []

    def _cond_order_branch_empty_for_fix(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> list[Violation]:
        order_id = str(action.args["order_id"])
        target_branch = str(action.args["branch_id"])
        if target_branch not in set(ctx.scope.branch_ids):
            return [
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="R06_BRANCH_SCOPE_STRICT",
                    resource_keys=[f"order:{order_id}"],
                    repairable=False,
                    sanitized_detail="Target branch_id is outside authorized branch scope.",
                )
            ]
        row = conn.execute(
            "SELECT branch_id FROM orders WHERE order_id = ? AND tenant_id = ?",
            (order_id, ctx.tenant_id),
        ).fetchone()
        if row is None:
            return [
                Violation(
                    code=ViolationCode.PRECONDITION_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="order_branch_empty_for_fix",
                    resource_keys=[f"order:{order_id}"],
                    repairable=False,
                    sanitized_detail=f"Order {order_id} does not exist.",
                )
            ]
        current_branch = str(row["branch_id"])
        if current_branch not in ("", "UNASSIGNED"):
            return [
                Violation(
                    code=ViolationCode.PRECONDITION_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="order_branch_empty_for_fix",
                    resource_keys=[f"order:{order_id}"],
                    repairable=True,
                    allowed_repair_ops=[EditOp.REMOVE],
                    sanitized_detail=(
                        f"Order {order_id} already has branch_id={current_branch!r}; "
                        "fix_branch only updates empty branch_id."
                    ),
                )
            ]
        return []

    def _cond_settlement_evidence_confirms_branch(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> list[Violation]:
        order_id = str(action.args["order_id"])
        target_branch = str(action.args["branch_id"])
        if not action.evidence_ids:
            return [
                Violation(
                    code=ViolationCode.MISSING_EVIDENCE,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="settlement_evidence_confirms_branch",
                    resource_keys=[f"order:{order_id}"],
                    repairable=True,
                    allowed_repair_ops=[EditOp.DEFER, EditOp.REMOVE],
                    sanitized_detail=(
                        "fix_branch requires settlement evidence confirming the branch."
                    ),
                )
            ]
        placeholders = ",".join("?" for _ in action.evidence_ids)
        rows = conn.execute(
            f"""
            SELECT evidence_id, branch_scope_json, order_id, eligibility, revoked
            FROM evidence
            WHERE tenant_id = ? AND evidence_id IN ({placeholders})
            """,
            (ctx.tenant_id, *action.evidence_ids),
        ).fetchall()
        valid = False
        for r in rows:
            if int(r["revoked"]) != 0:
                continue
            if str(r["eligibility"]) not in ELIGIBLE_ALLOCATION_STATUSES:
                continue
            if r["order_id"] is not None and str(r["order_id"]) != order_id:
                continue
            branches = json.loads(str(r["branch_scope_json"]))
            if target_branch in branches:
                valid = True
                break
        if not valid:
            return [
                Violation(
                    code=ViolationCode.INELIGIBLE_EVIDENCE,
                    stage=ViolationStage.VERIFICATION,
                    action_id=action.action_id,
                    rule_id="settlement_evidence_confirms_branch",
                    resource_keys=[f"order:{order_id}"],
                    repairable=True,
                    allowed_repair_ops=[EditOp.DEFER, EditOp.REMOVE],
                    sanitized_detail=(
                        f"Evidence does not confirm branch {target_branch!r} for order {order_id}."
                    ),
                )
            ]
        return []


__all__ = ["BusinessVerifier"]
