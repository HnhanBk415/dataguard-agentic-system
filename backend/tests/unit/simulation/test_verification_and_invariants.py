"""Unit tests for BE-03 baseline comparator, ALWAYS/AT_END invariants, and BusinessVerifier."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from dataguard.core import (
    TOOL_CATALOGUE,
    Action,
    ActionKind,
    BaselineDelta,
    EffectivePolicy,
    Plan,
    Principal,
    Role,
    RowChange,
    RowChangeOp,
    TaskGoal,
    TaskScope,
    Violation,
    ViolationCode,
    ViolationSeverity,
    ViolationStage,
    WriteToolName,
)
from dataguard.db.connection import create_readonly_snapshot
from dataguard.db.seed import DEMO_TENANT_ID, seed_demo_database
from dataguard.tools import ExecutionContext, get_default_tool_registry
from dataguard.verification import (
    BusinessVerifier,
    check_always_invariants,
    check_at_end_invariants,
    compare_violations,
    compute_source_records_digest,
    filter_blocking_violations,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
DATASETS_DIR = REPO_ROOT / "datasets"
FIXED_TIME = datetime(2026, 12, 10, 9, 0, 0, tzinfo=UTC)


@pytest.fixture()
def seeded_db_path(tmp_path: Path) -> Path:
    db_path = tmp_path / "domain.sqlite"
    seed_demo_database(db_path, DATASETS_DIR)
    return db_path


@pytest.fixture()
def demo_ctx() -> ExecutionContext:
    principal = Principal(
        user_id="req_branch_a",
        tenant_id=DEMO_TENANT_ID,
        roles=[Role.REQUESTER],
        branch_ids=["A"],
        permission_version=1,
    )
    scope = TaskScope(
        task_id="TASK-VER-001",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
        date_start=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        date_end_exclusive=datetime(2026, 12, 31, 0, 0, tzinfo=UTC),
        goals=[
            TaskGoal(
                goal_id="G1",
                description="Reconcile A101",
                required=True,
                target_entity_ids=["A101"],
            )
        ],
    )
    return ExecutionContext(
        plan_id="PLAN-VER-001",
        revision=0,
        principal=principal,
        scope=scope,
        simulated_at=FIXED_TIME,
    )


def test_baseline_compare_detects_new_worsened_unchanged_and_resolved() -> None:
    base_v = Violation(
        code=ViolationCode.PAYMENT_OVER_ALLOCATED,
        stage=ViolationStage.VERIFICATION,
        severity=ViolationSeverity.HARD,
        rule_id="R04_PAYMENT_BALANCE_CAP",
        resource_keys=["payment:P100"],
        magnitude=100_000,
        sanitized_detail="Pre-existing over-allocation on P100.",
    )
    unrelated_v = Violation(
        code=ViolationCode.ORDER_OVER_ALLOCATED,
        stage=ViolationStage.VERIFICATION,
        severity=ViolationSeverity.HARD,
        rule_id="R05_ORDER_PAYABLE_CAP",
        resource_keys=["order:C301"],
        magnitude=50_000,
        sanitized_detail="Unrelated pre-existing issue on C301.",
    )
    resolved_base_v = Violation(
        code=ViolationCode.AT_END_INVARIANT_FAILED,
        stage=ViolationStage.VERIFICATION,
        severity=ViolationSeverity.HARD,
        rule_id="R01_PAID_REQUIRES_FULL_ALLOCATION",
        resource_keys=["order:A102"],
        magnitude=200_000,
        sanitized_detail="Resolved issue on A102.",
    )

    worsened_curr = base_v.model_copy(update={"magnitude": 250_000})
    new_curr = Violation(
        code=ViolationCode.ORDER_OVER_ALLOCATED,
        stage=ViolationStage.VERIFICATION,
        severity=ViolationSeverity.HARD,
        rule_id="R05_ORDER_PAYABLE_CAP",
        resource_keys=["order:A101"],
        magnitude=10_000,
        sanitized_detail="New issue on A101.",
    )

    compared = compare_violations(
        [base_v, unrelated_v, resolved_base_v],
        [worsened_curr, unrelated_v, new_curr],
        include_resolved=True,
    )
    by_res = {tuple(v.resource_keys): v.baseline_delta for v in compared}
    assert by_res[("payment:P100",)] == BaselineDelta.WORSENED
    assert by_res[("order:C301",)] == BaselineDelta.UNCHANGED
    assert by_res[("order:A101",)] == BaselineDelta.NEW
    assert by_res[("order:A102",)] == BaselineDelta.RESOLVED

    # Unrelated UNCHANGED violation on C301 does not block work touching P100/A101
    blocking = filter_blocking_violations(compared, {"payment:P100", "order:A101"})
    blocking_keys = {tuple(v.resource_keys) for v in blocking}
    assert ("payment:P100",) in blocking_keys
    assert ("order:A101",) in blocking_keys
    assert ("order:C301",) not in blocking_keys
    assert ("order:A102",) not in blocking_keys


def test_always_invariant_catches_p100_cumulative_over_allocation(
    seeded_db_path: Path,
    demo_ctx: ExecutionContext,
) -> None:
    """Even if an extra eligible evidence row exists for (P100, A104), R04 blocks >600k."""
    conn = create_readonly_snapshot(seeded_db_path)
    registry = get_default_tool_registry()
    try:
        # Insert an individually eligible evidence edge for (P100, A104) to prove cumulative check
        conn.execute(
            """
            INSERT INTO evidence (
                evidence_id, tenant_id, branch_scope_json, relation, claim,
                source_id, source_record_id, source_hash, locator_json,
                payment_id, order_id, amount_bound_vnd, classification,
                allowed_uses_json, eligibility, evidence_version, revoked, created_at
            ) VALUES (
                'EV-P100-A104-SYN', ?, '["A"]', 'SETTLEMENT_1_TO_N', 'Synthetic extra edge',
                'IMP-STL-001', 'SR-STL-002', 'h', '{}',
                'P100', 'A104', 200000, 'financial_data',
                '["reconciliation","allocation"]', 'VERIFIED_FOR_ALLOCATION', 1, 0, ?
            )
            """,
            (DEMO_TENANT_ID, FIXED_TIME.isoformat()),
        )
        pairs = [
            ("a1", "P100", "A101", 250_000, "EV-P100-A101"),
            ("a2", "P100", "A102", 200_000, "EV-P100-A102"),
            ("a3", "P100", "A103", 150_000, "EV-P100-A103"),
            ("a4", "P100", "A104", 200_000, "EV-P100-A104-SYN"),
        ]
        for aid, pid, oid, amt, ev_id in pairs:
            registry.execute_action(
                conn,
                Action(
                    action_id=aid,
                    tool=WriteToolName.ALLOCATE_PAYMENT.value,
                    kind=ActionKind.WRITE,
                    args={"payment_id": pid, "order_id": oid, "amount_vnd": amt},
                    evidence_ids=[ev_id],
                ),
                demo_ctx,
            )

        digest = compute_source_records_digest(conn, DEMO_TENANT_ID)
        violations = check_always_invariants(
            conn, DEMO_TENANT_ID, demo_ctx.scope, baseline_source_digest=digest
        )
        over_alloc = [v for v in violations if v.code == ViolationCode.PAYMENT_OVER_ALLOCATED]
        assert len(over_alloc) == 1
        assert over_alloc[0].rule_id == "R04_PAYMENT_BALANCE_CAP"
        assert over_alloc[0].magnitude == 200_000
        assert "payment:P100" in over_alloc[0].resource_keys
    finally:
        conn.close()


def test_verifier_preconditions_reject_wrong_evidence_and_unconfirmed_payment(
    seeded_db_path: Path,
    demo_ctx: ExecutionContext,
) -> None:
    conn = create_readonly_snapshot(seeded_db_path)
    verifier = BusinessVerifier()
    contract = TOOL_CATALOGUE[WriteToolName.ALLOCATE_PAYMENT.value]
    try:
        # Wrong evidence pair: EV-P100-A101 used for A104
        bad_ev_action = Action(
            action_id="a_bad_ev",
            tool=WriteToolName.ALLOCATE_PAYMENT.value,
            kind=ActionKind.WRITE,
            args={"payment_id": "P100", "order_id": "A104", "amount_vnd": 200_000},
            evidence_ids=["EV-P100-A101"],
        )
        viols = verifier.check_preconditions(conn, bad_ev_action, demo_ctx, contract)
        assert any(v.code == ViolationCode.INELIGIBLE_EVIDENCE for v in viols)

        # Mark P101 reversed -> payment_exists_confirmed must fail
        conn.execute("UPDATE payments SET effective_status = 'Reversed' WHERE payment_id = 'P101'")
        rev_action = Action(
            action_id="a_rev_pay",
            tool=WriteToolName.ALLOCATE_PAYMENT.value,
            kind=ActionKind.WRITE,
            args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
            evidence_ids=["EV-P101-A104"],
        )
        viols2 = verifier.check_preconditions(conn, rev_action, demo_ctx, contract)
        assert any(v.code == ViolationCode.PAYMENT_NOT_CONFIRMED for v in viols2)
    finally:
        conn.close()


def test_at_end_catches_paid_without_full_allocation_and_missing_goal(
    seeded_db_path: Path,
    demo_ctx: ExecutionContext,
) -> None:
    conn = create_readonly_snapshot(seeded_db_path)
    try:
        conn.execute("UPDATE orders SET payment_status = 'Paid' WHERE order_id = 'A101'")
        plan_missing_goal = Plan(
            plan_id="PLAN-MISSING-G1",
            task_id=demo_ctx.scope.task_id,
            goal_refs=["G_OTHER"],
            actions=[],
        )
        viols = check_at_end_invariants(conn, DEMO_TENANT_ID, demo_ctx.scope, plan_missing_goal)
        codes = {v.code for v in viols}
        assert ViolationCode.AT_END_INVARIANT_FAILED in codes
        assert ViolationCode.GOAL_NOT_MET in codes
    finally:
        conn.close()


def test_verifier_catches_undeclared_side_effect_and_protected_table_write() -> None:
    verifier = BusinessVerifier()
    contract = TOOL_CATALOGUE[WriteToolName.UPDATE_PAYMENT_STATUS.value]
    policy = EffectivePolicy(
        policy_id="p1",
        policy_hash="hash-p1",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
    )
    action = Action(
        action_id="a1",
        tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
        kind=ActionKind.WRITE,
        args={"order_id": "A101", "status": "Paid"},
        evidence_ids=["EV-P100-A101"],
    )
    changes = [
        RowChange(
            table="payments",
            pk="P100",
            op=RowChangeOp.UPDATE,
            changed_fields=["amount_vnd"],
            action_id="a1",
        ),
        RowChange(
            table="orders",
            pk="A101",
            op=RowChangeOp.UPDATE,
            changed_fields=["amount_vnd"],
            action_id="a1",
        ),
    ]
    viols = verifier.check_undeclared_effects(action, contract, policy, changes)
    codes = {v.code for v in viols}
    assert ViolationCode.PROTECTED_TABLE_WRITE in codes
    assert ViolationCode.UNDECLARED_SIDE_EFFECT in codes
    assert all(not v.repairable for v in viols)
