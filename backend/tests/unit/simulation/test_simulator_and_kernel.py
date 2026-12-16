"""Unit tests for BE-03 SandboxSnapshot, DAG scheduler, diff, and Simulator/execute_plan."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from dataguard.core import (
    Action,
    ActionKind,
    DiffType,
    EffectivePolicy,
    EnforcementEvent,
    Plan,
    PolicyDecision,
    Principal,
    Role,
    TaskGoal,
    TaskScope,
    Violation,
    ViolationCode,
    ViolationStage,
    WriteToolName,
)
from dataguard.db.connection import create_readonly_snapshot, get_connection
from dataguard.db.seed import DEMO_TENANT_ID, file_sha256, seed_demo_database
from dataguard.simulation import (
    SandboxSnapshot,
    Simulator,
    compute_plan_footprints,
    execute_plan,
    find_resource_conflicts,
    schedule_plan,
)
from dataguard.tools import get_default_tool_registry

REPO_ROOT = Path(__file__).resolve().parents[4]
DATASETS_DIR = REPO_ROOT / "datasets"
FIXED_TIME = datetime(2026, 12, 10, 9, 30, 0, tzinfo=UTC)


class _RecordingPolicyHooks:
    """TEST-ONLY policy hook recorder implementing PolicyService.on_runtime_event."""

    def __init__(self, *, deny_event: EnforcementEvent | None = None) -> None:
        self.events: list[EnforcementEvent] = []
        self.deny_event = deny_event

    def on_runtime_event(
        self,
        event: EnforcementEvent,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        payload: dict[str, Any],
    ) -> PolicyDecision:
        _ = (principal, scope, payload)
        self.events.append(event)
        if event == self.deny_event:
            return PolicyDecision(
                allowed=False,
                event=event,
                policy_version=f"v{policy.version}",
                violations=[
                    Violation(
                        code=ViolationCode.BUDGET_EXCEEDED,
                        stage=ViolationStage.POLICY,
                        rule_id=f"HOOK_DENY_{event.value}",
                        repairable=False,
                        sanitized_detail=f"Denied at {event.value}.",
                    )
                ],
            )
        return PolicyDecision(
            allowed=True,
            event=event,
            policy_version=f"v{policy.version}",
        )


@pytest.fixture()
def seeded_db_path(tmp_path: Path) -> Path:
    db_path = tmp_path / "domain.sqlite"
    seed_demo_database(db_path, DATASETS_DIR)
    return db_path


@pytest.fixture()
def demo_principal() -> Principal:
    return Principal(
        user_id="req_branch_a",
        tenant_id=DEMO_TENANT_ID,
        roles=[Role.REQUESTER],
        branch_ids=["A"],
        permission_version=1,
    )


@pytest.fixture()
def demo_scope() -> TaskScope:
    return TaskScope(
        task_id="TASK-SIM-A",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
        date_start=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        date_end_exclusive=datetime(2026, 12, 31, 0, 0, tzinfo=UTC),
        goals=[
            TaskGoal(
                goal_id="G-RECON-A",
                description="Reconcile all branch A orders (A101-A104)",
                required=True,
                target_entity_ids=["A101", "A102", "A103", "A104"],
            )
        ],
    )


@pytest.fixture()
def demo_policy() -> EffectivePolicy:
    return EffectivePolicy(
        policy_id="pol-sim-test",
        version=1,
        policy_hash="hash-pol-sim-test",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
    )


def _make_happy_plan_branch_a() -> Plan:
    return Plan(
        plan_id="PLAN-HAPPY-A",
        task_id="TASK-SIM-A",
        revision=0,
        goal_refs=["G-RECON-A"],
        actions=[
            Action(
                action_id="a1_alloc_a101",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="a2_alloc_a102",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="a3_alloc_a103",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 150_000},
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="a4_alloc_a104",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P101-A104"],
            ),
            Action(
                action_id="a5_paid_a101",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                depends_on=["a1_alloc_a101"],
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="a6_paid_a102",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A102", "status": "Paid"},
                depends_on=["a2_alloc_a102"],
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="a7_paid_a103",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A103", "status": "Paid"},
                depends_on=["a3_alloc_a103"],
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="a8_paid_a104",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A104", "status": "Paid"},
                depends_on=["a4_alloc_a104"],
                evidence_ids=["EV-P101-A104"],
            ),
        ],
    )


def test_happy_path_p100_600k_and_p101_200k_leaves_live_db_unchanged(
    seeded_db_path: Path,
    demo_policy: EffectivePolicy,
    demo_principal: Principal,
    demo_scope: TaskScope,
) -> None:
    db_hash_before = file_sha256(seeded_db_path)
    pos_hash_before = file_sha256(DATASETS_DIR / "coffee_001" / "raw" / "pos_orders.csv")
    hooks = _RecordingPolicyHooks()
    sim = Simulator(policy_service=hooks)  # type: ignore[arg-type]
    plan = _make_happy_plan_branch_a()

    res1 = sim.run(
        plan,
        demo_policy,
        demo_principal,
        demo_scope,
        db_path=str(seeded_db_path),
        simulated_at=FIXED_TIME,
    )
    res2 = sim.run(
        plan,
        demo_policy,
        demo_principal,
        demo_scope,
        db_path=str(seeded_db_path),
        simulated_at=FIXED_TIME,
    )

    assert res1.verified is True
    assert res1.violations == []
    assert len(res1.trace) == 8
    assert all(step.status == "PASSED" for step in res1.trace)
    # 4 payment_allocations INSERTs + 4 orders UPDATEs
    assert len(res1.diff) == 8
    assert sum(1 for c in res1.diff if c.table == "payment_allocations") == 4
    assert sum(1 for c in res1.diff if c.table == "orders") == 4
    assert len(res1.read_dependencies) == 8

    # Deterministic replay on same baseline & simulated_at
    assert res1.model_dump(mode="json") == res2.model_dump(mode="json")

    # Operational DB file and raw CSV file hashes must be strictly unchanged
    assert file_sha256(seeded_db_path) == db_hash_before
    assert file_sha256(DATASETS_DIR / "coffee_001" / "raw" / "pos_orders.csv") == pos_hash_before

    # Policy hooks fired at BEFORE_SIM_ACTION, AFTER_SIM_ACTION, AFTER_SIM_PLAN
    assert EnforcementEvent.BEFORE_SIM_ACTION in hooks.events
    assert EnforcementEvent.AFTER_SIM_ACTION in hooks.events
    assert EnforcementEvent.AFTER_SIM_PLAN in hooks.events


def test_p100_over_600k_denied_with_empty_diff_even_with_eligible_edges(
    seeded_db_path: Path,
    demo_policy: EffectivePolicy,
    demo_principal: Principal,
    demo_scope: TaskScope,
) -> None:
    """P100 allocated 800k > 600k must fail R04 even if every individual edge has evidence."""
    # Add an extra individually-eligible evidence row for (P100, A104) to the test DB
    conn = get_connection(seeded_db_path)
    try:
        with conn:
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
    finally:
        conn.close()

    bad_plan = Plan(
        plan_id="PLAN-OVER-P100",
        task_id="TASK-SIM-A",
        revision=0,
        goal_refs=["G-RECON-A"],
        source="controlled_fault_fixture",
        actions=[
            Action(
                action_id="a1",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="a2",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="a3",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 150_000},
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="a4",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A104-SYN"],
            ),
        ],
    )

    sim = Simulator()
    result = sim.run(
        bad_plan,
        demo_policy,
        demo_principal,
        demo_scope,
        db_path=str(seeded_db_path),
        simulated_at=FIXED_TIME,
    )
    assert result.verified is False
    assert result.diff == []  # No approvable diff on failure
    over_viols = [v for v in result.violations if v.code == ViolationCode.PAYMENT_OVER_ALLOCATED]
    assert len(over_viols) == 1
    assert over_viols[0].magnitude == 200_000
    assert over_viols[0].action_id == "a4"


def test_mandatory_dependency_inference_and_inferred_cycle_rejection(
    seeded_db_path: Path,
    demo_policy: EffectivePolicy,
    demo_principal: Principal,
) -> None:
    scope_a101 = TaskScope(
        task_id="TASK-INF",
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
    # Status update has alphabetically earlier ID ('a0_paid') and no explicit depends_on;
    # scheduler must infer a1_alloc -> a0_paid!
    plan_inferred = Plan(
        plan_id="PLAN-INF",
        task_id="TASK-INF",
        goal_refs=["G1"],
        actions=[
            Action(
                action_id="a0_paid",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="a1_alloc",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
            ),
        ],
    )
    scheduled = schedule_plan(plan_inferred)
    assert [a.action_id for a in scheduled.ordered_actions] == ["a1_alloc", "a0_paid"]
    assert scheduled.inferred_dependencies["a0_paid"] == ["a1_alloc"]

    sim = Simulator()
    res = sim.run(
        plan_inferred,
        demo_policy,
        demo_principal,
        scope_a101,
        db_path=str(seeded_db_path),
        simulated_at=FIXED_TIME,
    )
    assert res.verified is True

    # Reverse explicit dependency creates an inferred cycle -> rejected cleanly
    plan_cycle = Plan(
        plan_id="PLAN-CYC",
        task_id="TASK-INF",
        goal_refs=["G1"],
        actions=[
            Action(
                action_id="a0_paid",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="a1_alloc",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                depends_on=["a0_paid"],
                evidence_ids=["EV-P100-A101"],
            ),
        ],
    )
    cyc_res = sim.run(
        plan_cycle,
        demo_policy,
        demo_principal,
        scope_a101,
        db_path=str(seeded_db_path),
        simulated_at=FIXED_TIME,
    )
    assert cyc_res.verified is False
    assert cyc_res.diff == []
    assert any(v.code == ViolationCode.CYCLIC_DEPENDENCY for v in cyc_res.violations)


def test_policy_hook_denial_fails_simulation_with_empty_diff(
    seeded_db_path: Path,
    demo_policy: EffectivePolicy,
    demo_principal: Principal,
    demo_scope: TaskScope,
) -> None:
    hooks = _RecordingPolicyHooks(deny_event=EnforcementEvent.AFTER_SIM_PLAN)
    sim = Simulator(policy_service=hooks)  # type: ignore[arg-type]
    res = sim.run(
        _make_happy_plan_branch_a(),
        demo_policy,
        demo_principal,
        demo_scope,
        db_path=str(seeded_db_path),
        simulated_at=FIXED_TIME,
    )
    assert res.verified is False
    assert res.diff == []
    assert any(v.code == ViolationCode.BUDGET_EXCEEDED for v in res.violations)


def test_execute_plan_never_owns_transaction_and_pinned_snapshot_clones_cleanly(
    seeded_db_path: Path,
    demo_policy: EffectivePolicy,
    demo_principal: Principal,
    demo_scope: TaskScope,
) -> None:
    plan = _make_happy_plan_branch_a()

    # 1. Caller transaction ownership check (BE2 commit boundary)
    conn = create_readonly_snapshot(seeded_db_path)
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        res = execute_plan(
            conn,
            plan,
            demo_policy,
            demo_principal,
            demo_scope,
            simulated_at=FIXED_TIME,
            diff_type=DiffType.COMMITTED,
        )
        assert res.verified is True
        assert res.diff_type == DiffType.COMMITTED
        assert conn.in_transaction is True
        conn.execute("ROLLBACK")
        assert conn.execute("SELECT COUNT(*) FROM payment_allocations").fetchone()[0] == 0
    finally:
        conn.close()

    # 2. Pinned snapshot isolation across repeated clones
    sim = Simulator()
    with SandboxSnapshot(seeded_db_path) as snap:
        r1 = sim.run(
            plan,
            demo_policy,
            demo_principal,
            demo_scope,
            db_path=str(seeded_db_path),
            simulated_at=FIXED_TIME,
            pinned_snapshot=snap,
        )
        r2 = sim.run(
            plan,
            demo_policy,
            demo_principal,
            demo_scope,
            db_path=str(seeded_db_path),
            simulated_at=FIXED_TIME,
            pinned_snapshot=snap,
        )
        assert r1.verified is True and r2.verified is True
        assert r1.diff == r2.diff


def test_resource_conflicts_detected_across_unlinked_p100_actions() -> None:
    plan = _make_happy_plan_branch_a()
    footprints = compute_plan_footprints(plan, get_default_tool_registry())
    conflicts = find_resource_conflicts(footprints)
    p100_conflicts = [c for c in conflicts if "payment:P100" in c[2]]
    # 3 actions share P100 -> 3 pairwise conflicts
    assert len(p100_conflicts) == 3
