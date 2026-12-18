"""ALWAYS and AT_END business invariants plus required TaskGoal verification (BE3)."""

from __future__ import annotations

import json
import sqlite3

from dataguard.core.base import sha256_canonical
from dataguard.core.plan import Plan
from dataguard.core.policy_model import TaskScope
from dataguard.core.violation import (
    EditOp,
    Violation,
    ViolationCode,
    ViolationSeverity,
    ViolationStage,
)

ELIGIBLE_ALLOCATION_STATUSES = frozenset({"VERIFIED_FOR_ALLOCATION", "CONFIRMED_MANUAL"})


def compute_source_records_digest(conn: sqlite3.Connection, tenant_id: str) -> str:
    """Compute a deterministic SHA-256 digest of all immutable source_records for a tenant."""
    rows = conn.execute(
        """
        SELECT source_record_id, import_id, branch_id, source_hash,
               sheet_name, row_number, record_pk, raw_payload_json, normalized_json
        FROM source_records
        WHERE tenant_id = ?
        ORDER BY source_record_id ASC
        """,
        (tenant_id,),
    ).fetchall()
    return sha256_canonical([dict(r) for r in rows])


def check_always_invariants(
    conn: sqlite3.Connection,
    tenant_id: str,
    scope: TaskScope,
    *,
    baseline_source_digest: str | None = None,
) -> list[Violation]:
    """Evaluate ALWAYS business invariants (R02, R04, R05, R07, R08) directly on SQLite state."""
    violations: list[Violation] = []

    # R02: Raw source records strictly immutable
    if baseline_source_digest is not None:
        current_digest = compute_source_records_digest(conn, tenant_id)
        if current_digest != baseline_source_digest:
            violations.append(
                Violation(
                    code=ViolationCode.PROTECTED_TABLE_WRITE,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="R02_RAW_SOURCES_IMMUTABLE",
                    resource_keys=["table:source_records"],
                    magnitude=1,
                    repairable=False,
                    sanitized_detail="Raw source_records table changed unexpectedly.",
                )
            )

    # R04: Total active allocations per payment <= effective confirmed payment amount
    payment_rows = conn.execute(
        """
        SELECT p.payment_id, p.amount_vnd, p.effective_status, p.branch_scope, p.currency,
               COALESCE(SUM(CASE WHEN a.status = 'Active' THEN a.amount_vnd ELSE 0 END), 0)
                   AS active_allocated
        FROM payments p
        LEFT JOIN payment_allocations a
            ON a.payment_id = p.payment_id AND a.tenant_id = p.tenant_id
        WHERE p.tenant_id = ?
        GROUP BY p.payment_id
        ORDER BY p.payment_id ASC
        """,
        (tenant_id,),
    ).fetchall()

    for row in payment_rows:
        payment_id = str(row["payment_id"])
        effective_status = str(row["effective_status"])
        active_allocated = int(row["active_allocated"])
        payment_amount = int(row["amount_vnd"])

        if effective_status != "Confirmed" and active_allocated > 0:
            violations.append(
                Violation(
                    code=ViolationCode.PAYMENT_NOT_CONFIRMED,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="R04_PAYMENT_BALANCE_CAP",
                    resource_keys=[f"payment:{payment_id}"],
                    magnitude=active_allocated,
                    repairable=True,
                    allowed_repair_ops=[EditOp.REMOVE, EditOp.REPLACE, EditOp.DEFER],
                    sanitized_detail=(
                        f"Payment {payment_id} is {effective_status} and cannot back "
                        f"active allocations ({active_allocated} VND)."
                    ),
                )
            )
        elif effective_status == "Confirmed" and active_allocated > payment_amount:
            excess = active_allocated - payment_amount
            violations.append(
                Violation(
                    code=ViolationCode.PAYMENT_OVER_ALLOCATED,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="R04_PAYMENT_BALANCE_CAP",
                    resource_keys=[f"payment:{payment_id}"],
                    magnitude=excess,
                    repairable=True,
                    allowed_repair_ops=[EditOp.REPLACE, EditOp.ADJUST, EditOp.REMOVE, EditOp.SPLIT],
                    sanitized_detail=(
                        f"Payment {payment_id} active allocations ({active_allocated} VND) "
                        f"exceed effective amount ({payment_amount} VND) by {excess} VND."
                    ),
                )
            )

    # R05: Total active allocations per order <= order payable amount
    order_rows = conn.execute(
        """
        SELECT o.order_id, o.amount_vnd, o.branch_id, o.currency,
               COALESCE(SUM(CASE WHEN a.status = 'Active' THEN a.amount_vnd ELSE 0 END), 0)
                   AS active_allocated
        FROM orders o
        LEFT JOIN payment_allocations a
            ON a.order_id = o.order_id AND a.tenant_id = o.tenant_id
        WHERE o.tenant_id = ?
        GROUP BY o.order_id
        ORDER BY o.order_id ASC
        """,
        (tenant_id,),
    ).fetchall()

    for row in order_rows:
        order_id = str(row["order_id"])
        active_allocated = int(row["active_allocated"])
        payable = int(row["amount_vnd"])
        if active_allocated > payable:
            excess = active_allocated - payable
            violations.append(
                Violation(
                    code=ViolationCode.ORDER_OVER_ALLOCATED,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="R05_ORDER_PAYABLE_CAP",
                    resource_keys=[f"order:{order_id}"],
                    magnitude=excess,
                    repairable=True,
                    allowed_repair_ops=[EditOp.ADJUST, EditOp.REMOVE],
                    sanitized_detail=(
                        f"Order {order_id} active allocations ({active_allocated} VND) "
                        f"exceed payable amount ({payable} VND) by {excess} VND."
                    ),
                )
            )

    # R07: Every active allocation must have eligible, unrevoked evidence matching exact pair & cap
    alloc_rows = conn.execute(
        """
        SELECT a.allocation_id, a.payment_id, a.order_id, a.amount_vnd, a.evidence_id,
               p.branch_scope AS payment_branch, p.currency AS payment_currency,
               o.branch_id AS order_branch, o.currency AS order_currency,
               e.payment_id AS ev_payment_id, e.order_id AS ev_order_id,
               e.amount_bound_vnd, e.eligibility, e.revoked, e.allowed_uses_json,
               e.relation
        FROM payment_allocations a
        JOIN payments p ON p.payment_id = a.payment_id
        JOIN orders o ON o.order_id = a.order_id
        LEFT JOIN evidence e ON e.evidence_id = a.evidence_id AND e.tenant_id = a.tenant_id
        WHERE a.tenant_id = ? AND a.status = 'Active'
        ORDER BY a.allocation_id ASC
        """,
        (tenant_id,),
    ).fetchall()

    pair_ev_totals: dict[tuple[str, str, str], int] = {}
    pair_ev_bounds: dict[tuple[str, str, str], int | None] = {}

    for row in alloc_rows:
        payment_id = str(row["payment_id"])
        order_id = str(row["order_id"])
        evidence_id = str(row["evidence_id"])
        amount_vnd = int(row["amount_vnd"])
        res_keys = [f"order:{order_id}", f"payment:{payment_id}"]

        if row["payment_branch"] != row["order_branch"]:
            violations.append(
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="R06_BRANCH_SCOPE_STRICT",
                    resource_keys=res_keys,
                    magnitude=amount_vnd,
                    repairable=False,
                    sanitized_detail=(
                        "Allocation crosses branch boundaries between payment and order."
                    ),
                )
            )

        if row["payment_currency"] != "VND" or row["order_currency"] != "VND":
            violations.append(
                Violation(
                    code=ViolationCode.ALWAYS_INVARIANT_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="R07_ELIGIBLE_EVIDENCE_REQUIRED",
                    resource_keys=res_keys,
                    magnitude=amount_vnd,
                    repairable=False,
                    sanitized_detail="Allocation currency mismatch (only integer VND supported).",
                )
            )

        allowed_uses: list[str] = []
        if row["allowed_uses_json"]:
            try:
                allowed_uses = json.loads(str(row["allowed_uses_json"]))
            except json.JSONDecodeError:
                allowed_uses = []

        ev_valid = (
            row["eligibility"] in ELIGIBLE_ALLOCATION_STATUSES
            and int(row["revoked"] or 0) == 0
            and row["ev_payment_id"] == payment_id
            and row["ev_order_id"] == order_id
            and "allocation" in allowed_uses
        )
        if not ev_valid:
            violations.append(
                Violation(
                    code=ViolationCode.INELIGIBLE_EVIDENCE,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="R07_ELIGIBLE_EVIDENCE_REQUIRED",
                    resource_keys=res_keys,
                    magnitude=amount_vnd,
                    repairable=True,
                    allowed_repair_ops=[EditOp.REPLACE, EditOp.REMOVE, EditOp.DEFER],
                    evidence_ids=[evidence_id],
                    sanitized_detail=(
                        f"Allocation ({payment_id} -> {order_id}) lacks eligible unrevoked "
                        f"evidence for the exact pair."
                    ),
                )
            )
        else:
            key = (payment_id, order_id, evidence_id)
            pair_ev_totals[key] = pair_ev_totals.get(key, 0) + amount_vnd
            pair_ev_bounds[key] = (
                int(row["amount_bound_vnd"]) if row["amount_bound_vnd"] is not None else None
            )

    for (payment_id, order_id, evidence_id), total in sorted(pair_ev_totals.items()):
        bound = pair_ev_bounds[(payment_id, order_id, evidence_id)]
        if bound is not None and total > bound:
            excess = total - bound
            violations.append(
                Violation(
                    code=ViolationCode.INELIGIBLE_EVIDENCE,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="R07_ELIGIBLE_EVIDENCE_REQUIRED",
                    resource_keys=[f"order:{order_id}", f"payment:{payment_id}"],
                    magnitude=excess,
                    repairable=True,
                    allowed_repair_ops=[EditOp.ADJUST, EditOp.REPLACE, EditOp.REMOVE],
                    evidence_ids=[evidence_id],
                    sanitized_detail=(
                        f"Active allocations ({total} VND) exceed evidence bound ({bound} VND) "
                        f"for ({payment_id} -> {order_id})."
                    ),
                )
            )

    # R08: Every payment_source_link must share provider_txn_id with its canonical payment
    link_rows = conn.execute(
        """
        SELECT l.link_id, l.payment_id, l.source_record_id,
               p.provider_id, p.provider_txn_id,
               sr.normalized_json
        FROM payment_source_links l
        JOIN payments p ON p.payment_id = l.payment_id
        JOIN source_records sr ON sr.source_record_id = l.source_record_id
        WHERE l.tenant_id = ?
        ORDER BY l.link_id ASC
        """,
        (tenant_id,),
    ).fetchall()

    for row in link_rows:
        try:
            normalized = json.loads(str(row["normalized_json"]))
        except json.JSONDecodeError:
            normalized = {}
        sr_txn = normalized.get("provider_txn_id")
        sr_provider = normalized.get("provider_id")
        if sr_txn is not None and str(sr_txn) != str(row["provider_txn_id"]):
            violations.append(
                Violation(
                    code=ViolationCode.ALWAYS_INVARIANT_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="R08_NO_DUPLICATE_CANONICAL_MONEY",
                    resource_keys=[
                        f"payment:{row['payment_id']}",
                        f"source_record:{row['source_record_id']}",
                    ],
                    magnitude=1,
                    repairable=False,
                    sanitized_detail=(
                        "payment_source_links references a source_record with mismatched "
                        "provider transaction identity."
                    ),
                )
            )
        elif sr_provider is not None and str(sr_provider) != str(row["provider_id"]):
            violations.append(
                Violation(
                    code=ViolationCode.ALWAYS_INVARIANT_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="R08_NO_DUPLICATE_CANONICAL_MONEY",
                    resource_keys=[
                        f"payment:{row['payment_id']}",
                        f"source_record:{row['source_record_id']}",
                    ],
                    magnitude=1,
                    repairable=False,
                    sanitized_detail=(
                        "payment_source_links references a source_record with mismatched "
                        "provider_id."
                    ),
                )
            )

    _ = scope
    return violations


def check_at_end_invariants(
    conn: sqlite3.Connection,
    tenant_id: str,
    scope: TaskScope,
    plan: Plan,
) -> list[Violation]:
    """Evaluate AT_END business invariants (R01, R03) and required TaskGoal satisfaction."""
    violations: list[Violation] = []

    # R01: Every order marked Paid must have active allocations == payable and zero open blockers
    paid_orders = conn.execute(
        """
        SELECT o.order_id, o.amount_vnd, o.branch_id,
               COALESCE(SUM(CASE WHEN a.status = 'Active' THEN a.amount_vnd ELSE 0 END), 0)
                   AS active_allocated,
               (SELECT COUNT(*) FROM review_cases rc
                WHERE rc.tenant_id = o.tenant_id
                  AND rc.order_id = o.order_id
                  AND rc.status = 'Open') AS open_reviews
        FROM orders o
        LEFT JOIN payment_allocations a
            ON a.order_id = o.order_id AND a.tenant_id = o.tenant_id
        WHERE o.tenant_id = ? AND o.payment_status = 'Paid'
        GROUP BY o.order_id
        ORDER BY o.order_id ASC
        """,
        (tenant_id,),
    ).fetchall()

    for row in paid_orders:
        order_id = str(row["order_id"])
        payable = int(row["amount_vnd"])
        allocated = int(row["active_allocated"])
        open_reviews = int(row["open_reviews"])

        if allocated != payable:
            violations.append(
                Violation(
                    code=ViolationCode.AT_END_INVARIANT_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="R01_PAID_REQUIRES_FULL_ALLOCATION",
                    resource_keys=[f"order:{order_id}"],
                    magnitude=abs(payable - allocated),
                    repairable=True,
                    allowed_repair_ops=[EditOp.ADJUST, EditOp.REPLACE, EditOp.DEFER, EditOp.REMOVE],
                    sanitized_detail=(
                        f"Order {order_id} is marked Paid with {allocated} VND allocated "
                        f"instead of full payable {payable} VND."
                    ),
                )
            )
        if open_reviews > 0:
            violations.append(
                Violation(
                    code=ViolationCode.AT_END_INVARIANT_FAILED,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="R01_PAID_REQUIRES_FULL_ALLOCATION",
                    resource_keys=[f"order:{order_id}"],
                    magnitude=open_reviews,
                    repairable=True,
                    allowed_repair_ops=[EditOp.DEFER, EditOp.REMOVE],
                    sanitized_detail=(
                        f"Order {order_id} cannot be marked Paid while {open_reviews} "
                        f"open review case(s) exist."
                    ),
                )
            )

    # R03: Heuristic / review-only evidence can never back a Paid order
    heuristic_paid = conn.execute(
        """
        SELECT o.order_id, a.payment_id, e.evidence_id
        FROM orders o
        JOIN payment_allocations a
            ON a.order_id = o.order_id AND a.tenant_id = o.tenant_id AND a.status = 'Active'
        JOIN evidence e
            ON e.evidence_id = a.evidence_id AND e.tenant_id = o.tenant_id
        WHERE o.tenant_id = ?
          AND o.payment_status = 'Paid'
          AND (e.relation = 'AMOUNT_DATE_HEURISTIC' OR e.eligibility = 'REVIEW_ONLY')
        ORDER BY o.order_id ASC
        """,
        (tenant_id,),
    ).fetchall()

    for row in heuristic_paid:
        violations.append(
            Violation(
                code=ViolationCode.AT_END_INVARIANT_FAILED,
                stage=ViolationStage.VERIFICATION,
                severity=ViolationSeverity.HARD,
                rule_id="R03_AMBIGUITY_MUST_REVIEW",
                resource_keys=[f"order:{row['order_id']}", f"payment:{row['payment_id']}"],
                magnitude=1,
                repairable=True,
                allowed_repair_ops=[EditOp.DEFER, EditOp.REPLACE, EditOp.REMOVE],
                evidence_ids=[str(row["evidence_id"])],
                sanitized_detail=(
                    f"Order {row['order_id']} marked Paid using heuristic/review-only evidence."
                ),
            )
        )

    # Required TaskGoal verification (immutable backend-owned goals)
    plan_goal_refs = set(plan.goal_refs)
    plan_review_order_ids = {
        str(a.args["order_id"])
        for a in plan.actions
        if a.tool == "create_review_case" and a.args.get("order_id")
    }
    for goal in scope.goals:
        if not goal.required:
            continue
        if goal.goal_id not in plan_goal_refs:
            violations.append(
                Violation(
                    code=ViolationCode.GOAL_NOT_MET,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id=f"GOAL_{goal.goal_id}",
                    resource_keys=[f"goal:{goal.goal_id}"],
                    magnitude=1,
                    repairable=True,
                    allowed_repair_ops=[EditOp.REPLACE, EditOp.ADJUST],
                    sanitized_detail=f"Plan omits required backend goal '{goal.goal_id}'.",
                )
            )
            continue

        if not goal.target_entity_ids:
            continue

        allow_partial = goal.allow_partial and scope.allow_partial_completion
        unsatisfied_targets: list[str] = []
        satisfied_count = 0

        for entity_id in goal.target_entity_ids:
            row = conn.execute(
                """
                SELECT o.order_id, o.amount_vnd, o.payment_status,
                       COALESCE(SUM(CASE WHEN a.status = 'Active' THEN a.amount_vnd ELSE 0 END), 0)
                           AS active_allocated,
                       (SELECT COUNT(*) FROM review_cases rc
                        WHERE rc.tenant_id = o.tenant_id
                          AND rc.order_id = o.order_id
                          AND rc.status = 'Open') AS open_reviews
                FROM orders o
                LEFT JOIN payment_allocations a
                    ON a.order_id = o.order_id AND a.tenant_id = o.tenant_id
                WHERE o.tenant_id = ? AND o.order_id = ?
                GROUP BY o.order_id
                """,
                (tenant_id, entity_id),
            ).fetchone()
            if row is None:
                unsatisfied_targets.append(entity_id)
                continue
            is_paid_clean = (
                str(row["payment_status"]) == "Paid"
                and int(row["active_allocated"]) == int(row["amount_vnd"])
                and int(row["open_reviews"]) == 0
            )
            is_deferred_review = allow_partial and (
                int(row["open_reviews"]) > 0 or entity_id in plan_review_order_ids
            )
            if is_paid_clean or is_deferred_review:
                satisfied_count += 1
            else:
                unsatisfied_targets.append(entity_id)

        if unsatisfied_targets and (not allow_partial or satisfied_count == 0):
            violations.append(
                Violation(
                    code=ViolationCode.GOAL_NOT_MET,
                    stage=ViolationStage.VERIFICATION,
                    severity=ViolationSeverity.HARD,
                    rule_id=f"GOAL_{goal.goal_id}",
                    resource_keys=[f"order:{eid}" for eid in sorted(unsatisfied_targets)],
                    magnitude=len(unsatisfied_targets),
                    repairable=True,
                    allowed_repair_ops=[EditOp.REPLACE, EditOp.ADJUST, EditOp.SPLIT],
                    sanitized_detail=(
                        f"Required goal '{goal.goal_id}' has {len(unsatisfied_targets)} "
                        f"unsatisfied target order(s)."
                    ),
                )
            )

    return violations


__all__ = [
    "ELIGIBLE_ALLOCATION_STATUSES",
    "check_always_invariants",
    "check_at_end_invariants",
    "compute_source_records_digest",
]
