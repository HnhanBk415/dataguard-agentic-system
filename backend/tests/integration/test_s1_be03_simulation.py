"""Sprint 1 cross-engine integration test: BE1 seed + BE2 Policy + BE3 Simulator + BE4 Harness."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from dataguard.core import (
    Action,
    ActionKind,
    Plan,
    Principal,
    Role,
    RunStatus,
    TaskGoal,
    TaskScope,
    ViolationCode,
    WriteToolName,
)
from dataguard.db.seed import DEMO_TENANT_ID, file_sha256, seed_demo_database
from dataguard.harness import ExecutionHarness
from dataguard.policy import PolicyCompiler, PolicyEnforcer
from dataguard.simulation import Simulator

REPO_ROOT = Path(__file__).resolve().parents[3]
DATASETS_DIR = REPO_ROOT / "datasets"
FIXED_TIME = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)


class _Be2PolicyServiceAdapter:
    """Thin adapter exposing BE2 PolicyCompiler + PolicyEnforcer as PolicyService."""

    def __init__(self, compiler: PolicyCompiler, enforcer: PolicyEnforcer) -> None:
        self._compiler = compiler
        self._enforcer = enforcer

    def compile_effective_policy(self, principal: Principal, scope: TaskScope):
        return self._compiler.compile_effective_policy(principal, scope)

    def authorize_read(self, policy, principal, scope, tool, args):
        return self._enforcer.authorize_read(policy, principal, scope, tool, args)

    def check_plan(self, plan, policy, principal, scope, conn):
        return self._enforcer.check_plan(plan, policy, principal, scope, conn)

    def on_runtime_event(self, event, policy, principal, scope, payload):
        from dataguard.core.policy_model import PolicyDecision

        _ = (principal, scope, payload)
        return PolicyDecision(allowed=True, event=event, policy_version=f"v{policy.version}")


def _build_harness(tmp_path: Path) -> tuple[ExecutionHarness, Path]:
    db_path = tmp_path / "domain.sqlite"
    seed_demo_database(db_path, DATASETS_DIR)
    policy_adapter = _Be2PolicyServiceAdapter(
        PolicyCompiler(),
        PolicyEnforcer(),
    )
    simulator = Simulator(policy_service=policy_adapter)  # type: ignore[arg-type]
    harness = ExecutionHarness(
        policy_service=policy_adapter,  # type: ignore[arg-type]
        simulation_service=simulator,
        db_path=db_path,
    )
    return harness, db_path


def test_s1_real_be1_be2_be3_be4_happy_path_and_negative_paths(tmp_path: Path) -> None:
    harness, db_path = _build_harness(tmp_path)
    db_hash_before = file_sha256(db_path)

    principal_a = Principal(
        user_id="req_branch_a",
        tenant_id=DEMO_TENANT_ID,
        roles=[Role.REQUESTER],
        branch_ids=["A"],
        permission_version=1,
    )
    scope_a = TaskScope(
        task_id="TASK-S1-INT",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
        date_start=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        date_end_exclusive=datetime(2026, 12, 31, 0, 0, tzinfo=UTC),
        goals=[
            TaskGoal(
                goal_id="G-A-800K",
                description="Reconcile A101-A104",
                required=True,
                target_entity_ids=["A101", "A102", "A103", "A104"],
            )
        ],
    )

    # 1. Happy path -> AWAITING_APPROVAL with 8 verified row changes and package_hash
    happy_plan = Plan(
        plan_id="PLAN-INT-HAPPY",
        task_id=scope_a.task_id,
        goal_refs=["G-A-800K"],
        actions=[
            Action(
                action_id="alloc_1",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="alloc_2",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="alloc_3",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 150_000},
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="alloc_4",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P101-A104"],
            ),
            Action(
                action_id="paid_1",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                depends_on=["alloc_1"],
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="paid_2",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A102", "status": "Paid"},
                depends_on=["alloc_2"],
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="paid_3",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A103", "status": "Paid"},
                depends_on=["alloc_3"],
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="paid_4",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A104", "status": "Paid"},
                depends_on=["alloc_4"],
                evidence_ids=["EV-P101-A104"],
            ),
        ],
    )
    ok_outcome = harness.prepare_plan(principal_a, scope_a, happy_plan, simulated_at=FIXED_TIME)
    assert ok_outcome.status == RunStatus.AWAITING_APPROVAL
    assert ok_outcome.package_hash is not None
    assert len(ok_outcome.diff) == 8
    assert ok_outcome.violations == []

    # 2. Cross-branch scope violation (B201) -> SAFE_STOP at BE2 Policy, zero diff
    cross_branch_plan = Plan(
        plan_id="PLAN-INT-B201",
        task_id=scope_a.task_id,
        goal_refs=["G-A-800K"],
        source="controlled_fault_fixture",
        actions=[
            Action(
                action_id="bad_b201",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P201", "order_id": "B201", "amount_vnd": 150_000},
                evidence_ids=["EV-P201-B201"],
            )
        ],
    )
    denied_outcome = harness.prepare_plan(
        principal_a, scope_a, cross_branch_plan, simulated_at=FIXED_TIME
    )
    assert denied_outcome.status == RunStatus.SAFE_STOP
    assert denied_outcome.diff == []
    assert any(v.code == ViolationCode.BRANCH_OUT_OF_SCOPE for v in denied_outcome.violations)

    # 3. Wrong evidence pair (caught by BE2 provenance guard or BE3 business verifier)
    wrong_ev_plan = Plan(
        plan_id="PLAN-INT-WRONGEV",
        task_id=scope_a.task_id,
        goal_refs=["G-A-800K"],
        source="controlled_fault_fixture",
        actions=[
            Action(
                action_id="bad_ev",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A101"],
            )
        ],
    )
    sim_fail_outcome = harness.prepare_plan(
        principal_a, scope_a, wrong_ev_plan, simulated_at=FIXED_TIME
    )
    assert sim_fail_outcome.status == RunStatus.NEEDS_REVIEW
    assert sim_fail_outcome.diff == []
    assert any(
        v.code in {ViolationCode.INELIGIBLE_EVIDENCE, ViolationCode.PROVENANCE_VIOLATION}
        for v in sim_fail_outcome.violations
    )

    # 4. Policy-valid action that violates BE3 business rule (Paid without allocation)
    paid_without_alloc_plan = Plan(
        plan_id="PLAN-INT-UNPAID",
        task_id=scope_a.task_id,
        goal_refs=["G-A-800K"],
        source="controlled_fault_fixture",
        actions=[
            Action(
                action_id="premature_paid",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                evidence_ids=["EV-P100-A101"],
            )
        ],
    )
    biz_fail_outcome = harness.prepare_plan(
        principal_a, scope_a, paid_without_alloc_plan, simulated_at=FIXED_TIME
    )
    assert biz_fail_outcome.status == RunStatus.NEEDS_REVIEW
    assert biz_fail_outcome.diff == []
    assert any(
        v.code == ViolationCode.INVALID_STATUS_TRANSITION for v in biz_fail_outcome.violations
    )

    # Operational DB file must never be mutated by any prepare/simulation run
    assert file_sha256(db_path) == db_hash_before
