"""Unit tests for Evidence Capability v1, Cumulative Budgets, and 7 Runtime Hooks."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dataguard.core import (
    Action,
    ActionKind,
    CumulativeBudget,
    EnforcementEvent,
    Plan,
    Principal,
    Role,
    RowChange,
    RowChangeOp,
    SimulationResult,
    SmtStatus,
    TaskGoal,
    TaskScope,
    ViolationCode,
    ViolationStage,
)
from dataguard.core.settings import load_settings
from dataguard.db.connection import get_connection
from dataguard.db.seed import seed_demo_database
from dataguard.policy import (
    CumulativeBudgetTracker,
    DefaultPolicyService,
    PolicyCompiler,
)

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def _principal_ab() -> Principal:
    return Principal(
        user_id="acc_branch_ab",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=["A", "B"],
        permission_version=1,
    )


def _scope_a(*, purpose: str = "reconciliation") -> TaskScope:
    return TaskScope(
        task_id="TASK-CAP-001",
        tenant_id="coffee-001",
        branch_ids=["A"],
        date_start=datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ),
        date_end_exclusive=datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
        purpose=purpose,
        goals=[TaskGoal(goal_id="G1", description="Reconcile branch A orders")],
    )


def _seed_db(tmp_path: Path, name: str = "cap_budget_test.sqlite") -> Path:
    db_file = tmp_path / name
    seed_demo_database(
        db_file,
        load_settings().resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    return db_file


def _insert_custom_evidence(
    db_file: Path,
    *,
    evidence_id: str,
    branch_scope: list[str],
    relation: str,
    eligibility: str,
    payment_id: str | None = "P100",
    order_id: str | None = "A101",
    amount_bound_vnd: int | None = 250_000,
    allowed_uses: list[str] | None = None,
    revoked: int = 0,
) -> None:
    uses = allowed_uses if allowed_uses is not None else ["reconciliation", "allocation"]
    conn = get_connection(db_file)
    try:
        sr_row = conn.execute(
            "SELECT source_hash FROM source_records WHERE source_record_id = 'SR-BANK-002'"
        ).fetchone()
        real_hash = str(sr_row["source_hash"]) if sr_row is not None else "hash-bank"
        entity_id = order_id or payment_id or "A101"
        with conn:
            conn.execute(
                """
                INSERT INTO evidence (
                    evidence_id, tenant_id, branch_scope_json, relation, claim,
                    source_id, source_record_id, source_hash, locator_json,
                    payment_id, order_id, amount_bound_vnd, classification,
                    allowed_uses_json, eligibility, evidence_version, revoked, created_at
                ) VALUES (
                    ?, 'coffee-001', ?, ?, 'Synthetic test evidence',
                    'IMP-BANK-001', 'SR-BANK-002', ?, '{}',
                    ?, ?, ?, 'financial_data',
                    ?, ?, 1, ?, '2026-12-09T17:00:00+00:00'
                )
                """,
                (
                    evidence_id,
                    json.dumps(branch_scope),
                    relation,
                    real_hash,
                    payment_id,
                    order_id,
                    amount_bound_vnd,
                    json.dumps(uses),
                    eligibility,
                    revoked,
                ),
            )
            conn.execute(
                """
                INSERT INTO evidence_edges (
                    edge_id, tenant_id, edge_type, from_node_type, from_node_id,
                    to_node_type, to_node_id, version, created_at
                ) VALUES (?, 'coffee-001', 'MATCHED_BY', 'CanonicalEntity', ?, 'Evidence', ?, 1,
                          '2026-12-09T17:00:00+00:00')
                """,
                (f"ED-TEST-{evidence_id}", entity_id, evidence_id),
            )
    finally:
        conn.close()


def test_evidence_capability_enforces_eligibility_heuristics_pair_and_cap(
    tmp_path: Path,
) -> None:
    db_file = _seed_db(tmp_path)
    svc = DefaultPolicyService(load_settings(db_path=db_file))
    principal = _principal_ab()
    scope = _scope_a()
    policy = svc.compile_effective_policy(principal, scope)

    _insert_custom_evidence(
        db_file,
        evidence_id="EV-REVOKED",
        branch_scope=["A"],
        relation="EXACT_ORDER_REF",
        eligibility="REVOKED",
        revoked=1,
    )
    _insert_custom_evidence(
        db_file,
        evidence_id="EV-HEURISTIC",
        branch_scope=["A"],
        relation="AMOUNT_DATE_HEURISTIC",
        eligibility="REVIEW_ONLY",
        payment_id="P101",
        order_id="A104",
        amount_bound_vnd=200_000,
    )
    _insert_custom_evidence(
        db_file,
        evidence_id="EV-REVIEW-ONLY",
        branch_scope=["A"],
        relation="SETTLEMENT_1_TO_N",
        eligibility="REVIEW_ONLY",
        payment_id="P101",
        order_id="A104",
        amount_bound_vnd=200_000,
    )
    _insert_custom_evidence(
        db_file,
        evidence_id="EV-AUDIT-ONLY-USE",
        branch_scope=["A"],
        relation="EXACT_ORDER_REF",
        eligibility="VERIFIED_FOR_ALLOCATION",
        payment_id="P101",
        order_id="A104",
        amount_bound_vnd=200_000,
        allowed_uses=["audit_only"],
    )

    conn = get_connection(db_file, read_only=True)
    try:
        # 1. Valid seeded evidence passes check_plan
        ok_plan = Plan(
            plan_id="PLAN-EV-OK",
            task_id=scope.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="a1",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                    evidence_ids=["EV-P100-A101"],
                    goal_ids=["G1"],
                ),
                Action(
                    action_id="a2",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                    evidence_ids=["EV-P101-A104"],
                    goal_ids=["G1"],
                ),
            ],
        )
        assert svc.check_plan(ok_plan, policy, principal, scope, conn).allowed is True

        # 2. Revoked, heuristic, and REVIEW_ONLY denied for allocate_payment
        for bad_ev in ("EV-REVOKED", "EV-HEURISTIC", "EV-REVIEW-ONLY"):
            plan = Plan(
                plan_id=f"PLAN-{bad_ev}",
                task_id=scope.task_id,
                goal_refs=["G1"],
                actions=[
                    Action(
                        action_id="bad_alloc",
                        tool="allocate_payment",
                        kind=ActionKind.WRITE,
                        args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                        evidence_ids=[bad_ev],
                        goal_ids=["G1"],
                    )
                ],
            )
            dec = svc.check_plan(plan, policy, principal, scope, conn)
            assert dec.allowed is False
            assert dec.violations[0].code == ViolationCode.INELIGIBLE_EVIDENCE
            assert dec.violations[0].stage == ViolationStage.PROVENANCE

        # 3. Heuristic / REVIEW_ONLY cannot mark order Paid, BUT CAN create_review_case
        paid_heuristic = Plan(
            plan_id="PLAN-PAID-HEUR",
            task_id=scope.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="paid_h",
                    tool="update_payment_status",
                    kind=ActionKind.WRITE,
                    args={"order_id": "A104", "status": "Paid"},
                    evidence_ids=["EV-HEURISTIC"],
                    goal_ids=["G1"],
                )
            ],
        )
        paid_dec = svc.check_plan(paid_heuristic, policy, principal, scope, conn)
        assert paid_dec.allowed is False
        assert paid_dec.violations[0].code == ViolationCode.INELIGIBLE_EVIDENCE

        review_heuristic = Plan(
            plan_id="PLAN-REV-HEUR",
            task_id=scope.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="rev_h",
                    tool="create_review_case",
                    kind=ActionKind.WRITE,
                    args={"order_id": "A104", "payment_id": "P101", "reason_code": "AMBIGUOUS"},
                    evidence_ids=["EV-HEURISTIC"],
                    goal_ids=["G1"],
                )
            ],
        )
        assert svc.check_plan(review_heuristic, policy, principal, scope, conn).allowed is True

        # 4. audit_only capability denied -> CAPABILITY_DENIED
        audit_only_plan = Plan(
            plan_id="PLAN-CAP-USE",
            task_id=scope.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="cap1",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                    evidence_ids=["EV-AUDIT-ONLY-USE"],
                    goal_ids=["G1"],
                )
            ],
        )
        cap_dec = svc.check_plan(audit_only_plan, policy, principal, scope, conn)
        assert cap_dec.allowed is False
        assert cap_dec.violations[0].code == ViolationCode.CAPABILITY_DENIED

        # 5. Mismatched (payment_id, order_id) pair -> PROVENANCE_VIOLATION
        wrong_pair = Plan(
            plan_id="PLAN-WRONG-PAIR",
            task_id=scope.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="wp1",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P100", "order_id": "A104", "amount_vnd": 200_000},
                    evidence_ids=["EV-P101-A104"],
                    goal_ids=["G1"],
                )
            ],
        )
        wp_dec = svc.check_plan(wrong_pair, policy, principal, scope, conn)
        assert wp_dec.allowed is False
        assert wp_dec.violations[0].code == ViolationCode.PROVENANCE_VIOLATION

        # 6. Exceeds evidence amount_bound_vnd -> CAPABILITY_DENIED with magnitude
        over_ev_cap = Plan(
            plan_id="PLAN-OVER-EVCAP",
            task_id=scope.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="oc1",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 300_000},
                    evidence_ids=["EV-P100-A101"],
                    goal_ids=["G1"],
                )
            ],
        )
        oc_dec = svc.check_plan(over_ev_cap, policy, principal, scope, conn)
        assert oc_dec.allowed is False
        assert oc_dec.violations[0].code == ViolationCode.CAPABILITY_DENIED
        assert oc_dec.violations[0].magnitude == 50_000

        # 7. Cross-branch evidence attached to branch A action -> BRANCH_OUT_OF_SCOPE (no leak)
        cross_ev_plan = Plan(
            plan_id="PLAN-CROSS-EV",
            task_id=scope.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="cev1",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                    evidence_ids=["EV-P201-B201"],
                    goal_ids=["G1"],
                )
            ],
        )
        cross_dec = svc.check_plan(cross_ev_plan, policy, principal, scope, conn)
        assert cross_dec.allowed is False
        assert cross_dec.violations[0].code == ViolationCode.BRANCH_OUT_OF_SCOPE
        assert cross_dec.violations[0].repairable is False
        assert "B201" not in cross_dec.violations[0].sanitized_detail
        assert "P201" not in cross_dec.violations[0].sanitized_detail
    finally:
        conn.close()


def test_cumulative_budgets_never_reset_and_cover_amount_ops_and_induced_records(
    tmp_path: Path,
) -> None:
    db_file = _seed_db(tmp_path)
    svc = DefaultPolicyService(load_settings(db_path=db_file))
    principal = _principal_ab()
    scope = _scope_a()
    base_policy = svc.compile_effective_policy(principal, scope)

    plan_two_allocs = Plan(
        plan_id="PLAN-BUDGET-TEST",
        task_id=scope.task_id,
        goal_refs=["G1"],
        actions=[
            Action(
                action_id="b1",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
                goal_ids=["G1"],
            ),
            Action(
                action_id="b2",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A102"],
                goal_ids=["G1"],
            ),
        ],
    )

    conn = get_connection(db_file, read_only=True)
    try:
        # Each individual allocation (250k, 200k) <= 400k, yet cumulative 450k > 400k -> denied
        tight_amount_policy = base_policy.model_copy(
            update={
                "budgets": CumulativeBudget(
                    max_affected_records=100,
                    max_gross_allocation_vnd=400_000,
                    max_operations=50,
                )
            }
        )
        amt_dec = svc.check_plan(plan_two_allocs, tight_amount_policy, principal, scope, conn)
        assert amt_dec.allowed is False
        assert any(
            v.code == ViolationCode.BUDGET_EXCEEDED
            and v.rule_id == "BUDGET_MAX_GROSS_ALLOCATION_VND"
            and v.magnitude == 50_000
            for v in amt_dec.violations
        )

        # Max operations = 1 -> 2nd action exceeds cumulative operation budget
        tight_ops_policy = base_policy.model_copy(
            update={
                "budgets": CumulativeBudget(
                    max_affected_records=100,
                    max_gross_allocation_vnd=50_000_000,
                    max_operations=1,
                )
            }
        )
        ops_dec = svc.check_plan(plan_two_allocs, tight_ops_policy, principal, scope, conn)
        assert ops_dec.allowed is False
        assert any(
            v.code == ViolationCode.BUDGET_EXCEEDED and v.rule_id == "BUDGET_MAX_OPERATIONS"
            for v in ops_dec.violations
        )

        # Max affected distinct records = 3 (P100, A101, A102 ok statically -> 3 distinct)
        # Adding one induced RowChange on payment_allocations pushes distinct records to 4 -> fails
        tight_rec_policy = base_policy.model_copy(
            update={
                "budgets": CumulativeBudget(
                    max_affected_records=3,
                    max_gross_allocation_vnd=50_000_000,
                    max_operations=50,
                )
            }
        )
        assert svc.check_plan(plan_two_allocs, tight_rec_policy, principal, scope, conn).allowed

        sim_with_induced = SimulationResult(
            verified=True,
            plan_id=plan_two_allocs.plan_id,
            revision=0,
            snapshot_id="snap-1",
            data_version=1,
            diff=[
                RowChange(
                    table="orders",
                    pk="A101",
                    op=RowChangeOp.UPDATE,
                    before={"payment_status": "Pending"},
                    after={"payment_status": "Paid"},
                    changed_fields=["payment_status"],
                    action_id="b1",
                ),
                RowChange(
                    table="payment_allocations",
                    pk="ALLOC-IND-1",
                    op=RowChangeOp.INSERT,
                    after={
                        "allocation_id": "ALLOC-IND-1",
                        "payment_id": "P100",
                        "order_id": "A101",
                        "amount_vnd": 250_000,
                        "evidence_id": "EV-P100-A101",
                        "idempotency_key": "k1",
                        "status": "Active",
                    },
                    changed_fields=[
                        "payment_id",
                        "order_id",
                        "amount_vnd",
                        "evidence_id",
                        "idempotency_key",
                        "status",
                    ],
                    induced=True,
                    action_id="b1",
                ),
            ],
        )
        plan_dec = svc.on_runtime_event(
            EnforcementEvent.AFTER_SIM_PLAN,
            tight_rec_policy,
            principal,
            scope,
            {"plan": plan_two_allocs, "simulation": sim_with_induced},
        )
        assert plan_dec.allowed is False
        assert any(
            v.code == ViolationCode.BUDGET_EXCEEDED
            and v.rule_id == "BUDGET_MAX_AFFECTED_RECORDS"
            for v in plan_dec.violations
        )
    finally:
        conn.close()


def test_all_seven_runtime_enforcement_hooks_block_protected_writes_and_bad_fields(
    tmp_path: Path,
) -> None:
    db_file = _seed_db(tmp_path)
    svc = DefaultPolicyService(load_settings(db_path=db_file))
    principal = _principal_ab()
    scope = _scope_a()
    policy = svc.compile_effective_policy(principal, scope)

    # compare_policy proves valid restriction via Z3 SMT (UNSAT)
    assert svc.compare_policy(policy, policy).status == SmtStatus.UNSAT
    diff_pol = PolicyCompiler(load_settings()).restrict_policy(
        policy,
        allowed_tools={"search_orders"},
    )
    assert svc.compare_policy(policy, diff_pol).status == SmtStatus.UNSAT

    # 1. BEFORE_READ
    assert (
        svc.on_runtime_event(
            EnforcementEvent.BEFORE_READ,
            policy,
            principal,
            scope,
            {"tool": "search_orders", "args": {"limit": 20, "offset": 0}},
        ).allowed
        is True
    )
    assert (
        svc.on_runtime_event(
            EnforcementEvent.BEFORE_READ,
            policy,
            principal,
            scope,
            {"tool": "allocate_payment", "args": {}},
        ).allowed
        is False
    )

    # 2. BEFORE_SIM_ACTION
    valid_action = Action(
        action_id="act_1",
        tool="allocate_payment",
        kind=ActionKind.WRITE,
        args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
        evidence_ids=["EV-P100-A101"],
        goal_ids=["G1"],
    )
    tracker = CumulativeBudgetTracker(policy.budgets)
    conn = get_connection(db_file, read_only=True)
    try:
        before_sim_ok = svc.on_runtime_event(
            EnforcementEvent.BEFORE_SIM_ACTION,
            policy,
            principal,
            scope,
            {"action": valid_action, "conn": conn, "budget_tracker": tracker},
        )
        assert before_sim_ok.allowed is True
    finally:
        conn.close()

    # 3 & 6. AFTER_SIM_ACTION & AFTER_REAL_ACTION reject protected tables & disallowed columns
    raw_mutation = RowChange(
        table="source_records",
        pk="SR-POS-002",
        op=RowChangeOp.UPDATE,
        before={"normalized_json": "{}"},
        after={"normalized_json": '{"tampered": true}'},
        changed_fields=["normalized_json"],
        action_id="act_1",
    )
    payment_mutation = RowChange(
        table="payments",
        pk="P100",
        op=RowChangeOp.UPDATE,
        before={"amount_vnd": 600_000},
        after={"amount_vnd": 999_999},
        changed_fields=["amount_vnd"],
        action_id="act_1",
    )
    disallowed_order_col = RowChange(
        table="orders",
        pk="A101",
        op=RowChangeOp.UPDATE,
        before={"amount_vnd": 250_000},
        after={"amount_vnd": 1},
        changed_fields=[],  # Intentionally omitted to test deep diff inspection
        action_id="act_1",
    )

    for hook in (EnforcementEvent.AFTER_SIM_ACTION, EnforcementEvent.AFTER_REAL_ACTION):
        for bad_change in (raw_mutation, payment_mutation, disallowed_order_col):
            dec = svc.on_runtime_event(
                hook,
                policy,
                principal,
                scope,
                {"row_changes": [bad_change], "action_id": "act_1"},
            )
            assert dec.allowed is False
            assert dec.event == hook
            assert any(
                v.code == ViolationCode.PROTECTED_TABLE_WRITE and not v.repairable
                for v in dec.violations
            )

        # Out-of-scope row mutation inside RowChange is blocked without leak
        cross_row = RowChange(
            table="orders",
            pk="B201",
            op=RowChangeOp.UPDATE,
            before={"branch_id": "B", "payment_status": "Pending"},
            after={"branch_id": "B", "payment_status": "Paid"},
            changed_fields=["payment_status"],
            action_id="act_1",
        )
        cross_dec = svc.on_runtime_event(
            hook,
            policy,
            principal,
            scope,
            {"row_changes": [cross_row], "action_id": "act_1"},
        )
        assert cross_dec.allowed is False
        assert any(v.code == ViolationCode.BRANCH_OUT_OF_SCOPE for v in cross_dec.violations)

    # 4, 5, 7. AFTER_SIM_PLAN, BEFORE_COMMIT, BEFORE_TX_COMMIT
    valid_plan = Plan(
        plan_id="PLAN-HOOKS",
        task_id=scope.task_id,
        goal_refs=["G1"],
        actions=[valid_action],
    )
    valid_change = RowChange(
        table="payment_allocations",
        pk="ALLOC-1",
        op=RowChangeOp.INSERT,
        after={
            "allocation_id": "ALLOC-1",
            "tenant_id": "coffee-001",
            "payment_id": "P100",
            "order_id": "A101",
            "amount_vnd": 250_000,
            "evidence_id": "EV-P100-A101",
            "idempotency_key": "idem-1",
            "status": "Active",
        },
        changed_fields=[
            "payment_id",
            "order_id",
            "amount_vnd",
            "evidence_id",
            "idempotency_key",
            "status",
        ],
        action_id="act_1",
    )

    conn = get_connection(db_file, read_only=True)
    try:
        assert (
            svc.on_runtime_event(
                EnforcementEvent.BEFORE_COMMIT,
                policy,
                principal,
                scope,
                {"plan": valid_plan, "conn": conn, "approved": True},
            ).allowed
            is True
        )
        assert (
            svc.on_runtime_event(
                EnforcementEvent.BEFORE_COMMIT,
                policy,
                principal,
                scope,
                {"plan": valid_plan, "conn": conn, "approved": False},
            ).allowed
            is False
        )
    finally:
        conn.close()

    assert (
        svc.on_runtime_event(
            EnforcementEvent.BEFORE_TX_COMMIT,
            policy,
            principal,
            scope,
            {"plan": valid_plan, "committed_diff": [valid_change]},
        ).allowed
        is True
    )
    assert (
        svc.on_runtime_event(
            EnforcementEvent.BEFORE_TX_COMMIT,
            policy,
            principal,
            scope,
            {"plan": valid_plan, "committed_diff": [raw_mutation]},
        ).allowed
        is False
    )
