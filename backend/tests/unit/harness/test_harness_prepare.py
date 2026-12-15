"""Unit tests for ExecutionHarness.prepare_plan, RunStore, idempotency, and scope isolation."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from tests.fixtures.doubles import FakePolicyService, FakeSimulationService

from dataguard.core import (
    Action,
    ActionKind,
    Plan,
    Principal,
    Role,
    RunStatus,
    TaskGoal,
    TaskScope,
    Violation,
    ViolationCode,
    ViolationStage,
)
from dataguard.core.settings import load_settings
from dataguard.db.seed import file_sha256, seed_demo_database
from dataguard.harness import ExecutionHarness, RunStoreError

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def _principal(user_id: str = "acc_a", branches: list[str] | None = None) -> Principal:
    return Principal(
        user_id=user_id,
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=branches or ["A", "B"],
        permission_version=1,
    )


def _scope(branches: list[str] | None = None) -> TaskScope:
    return TaskScope(
        task_id="TASK-HARNESS-001",
        tenant_id="coffee-001",
        branch_ids=branches or ["A"],
        date_start=datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ),
        date_end_exclusive=datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
        goals=[TaskGoal(goal_id="G-A", description="Reconcile branch A")],
    )


def _hand_written_plan() -> Plan:
    return Plan(
        plan_id="PLAN-MANUAL-001",
        task_id="TASK-HARNESS-001",
        revision=0,
        goal_refs=["G-A"],
        actions=[
            Action(
                action_id="a1",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
                goal_ids=["G-A"],
            ),
            Action(
                action_id="a2",
                tool="update_payment_status",
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                depends_on=["a1"],
                evidence_ids=["EV-P100-A101"],
                goal_ids=["G-A"],
            ),
        ],
    )


def test_hand_written_plan_happy_path_prepares_package_without_mutating_db(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "harness_demo.sqlite"
    seed_demo_database(
        db_file,
        load_settings().resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    before_hash = file_sha256(db_file)

    policy_svc = FakePolicyService()
    sim_svc = FakeSimulationService(verified=True)
    harness = ExecutionHarness(
        policy_service=policy_svc,
        simulation_service=sim_svc,
        db_path=db_file,
    )
    fixed_time = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)

    outcome = harness.prepare_plan(
        _principal(),
        _scope(["A"]),
        _hand_written_plan(),
        simulated_at=fixed_time,
    )

    assert outcome.status == RunStatus.AWAITING_APPROVAL
    assert outcome.package_hash is not None
    assert len(outcome.diff) == 1
    assert outcome.violations == []
    assert policy_svc.plan_check_calls == 1
    assert sim_svc.run_calls == 1
    assert [e.event_type for e in outcome.trace] == [
        "RUN_STARTED",
        "POLICY_AUTHORIZED",
        "SIMULATION_VERIFIED",
        "PACKAGE_PREPARED",
    ]
    # Verify trace hash chaining
    assert outcome.trace[0].prev_hash is None
    for prev_evt, cur_evt in zip(outcome.trace, outcome.trace[1:], strict=False):
        assert cur_evt.prev_hash == prev_evt.event_hash
        assert cur_evt.event_hash is not None

    # Operational DB remains strictly unmodified during prepare
    assert file_sha256(db_file) == before_hash


def test_empty_verified_diff_returns_nothing_to_do(tmp_path: Path) -> None:
    harness = ExecutionHarness(
        policy_service=FakePolicyService(),
        simulation_service=FakeSimulationService(verified=True, diff=[]),
        db_path=tmp_path / "none.sqlite",
    )
    outcome = harness.prepare_plan(_principal(), _scope(["A"]), _hand_written_plan())
    assert outcome.status == RunStatus.NOTHING_TO_DO
    assert outcome.diff == []
    assert outcome.package_hash is None


def test_policy_denial_returns_safe_stop_and_never_runs_simulation(tmp_path: Path) -> None:
    policy_svc = FakePolicyService(
        denied_plan_violations=[
            Violation(
                code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                stage=ViolationStage.POLICY,
                action_id="a1",
                rule_id="P_BRANCH_SCOPE",
                repairable=False,
                sanitized_detail="Target record is outside authorized branch scope.",
            )
        ]
    )
    sim_svc = FakeSimulationService(verified=True)
    harness = ExecutionHarness(
        policy_service=policy_svc,
        simulation_service=sim_svc,
        db_path=tmp_path / "none.sqlite",
    )

    outcome = harness.prepare_plan(_principal(), _scope(["A"]), _hand_written_plan())

    assert outcome.status == RunStatus.SAFE_STOP
    assert sim_svc.run_calls == 0
    assert outcome.diff == []
    assert outcome.package_hash is None
    assert outcome.violations[0].code == ViolationCode.BRANCH_OUT_OF_SCOPE


def test_simulation_failure_returns_needs_review_with_no_approvable_diff(tmp_path: Path) -> None:
    sim_violation = Violation(
        code=ViolationCode.PAYMENT_OVER_ALLOCATED,
        stage=ViolationStage.VERIFICATION,
        action_id="a4",
        rule_id="R04_PAYMENT_BALANCE_CAP",
        resource_keys=["payment:P100"],
        magnitude=200_000,
        repairable=True,
        sanitized_detail="Total proposed allocations exceed confirmed payment balance by 200000.",
    )
    harness = ExecutionHarness(
        policy_service=FakePolicyService(),
        simulation_service=FakeSimulationService(verified=False, violations=[sim_violation]),
        db_path=tmp_path / "none.sqlite",
    )

    outcome = harness.prepare_plan(_principal(), _scope(["A"]), _hand_written_plan())

    assert outcome.status == RunStatus.NEEDS_REVIEW
    assert outcome.diff == []
    assert outcome.package_hash is None
    assert outcome.unresolved_goals == ["G-A"]
    assert outcome.violations[0].magnitude == 200_000


def test_idempotency_replay_conflict_and_cross_branch_load_isolation(tmp_path: Path) -> None:
    sim_svc = FakeSimulationService(verified=True)
    harness = ExecutionHarness(
        policy_service=FakePolicyService(),
        simulation_service=sim_svc,
        db_path=tmp_path / "none.sqlite",
    )
    principal_a = _principal("acc_a", ["A"])
    plan = _hand_written_plan()

    first = harness.prepare_plan(principal_a, _scope(["A"]), plan, idempotency_key="idem-001")
    second = harness.prepare_plan(principal_a, _scope(["A"]), plan, idempotency_key="idem-001")
    assert second.run_id == first.run_id
    assert sim_svc.run_calls == 1  # Replayed without duplicating execution

    # Reusing same idempotency key with different plan raises IDEMPOTENCY_CONFLICT
    other_plan = Plan(
        plan_id="PLAN-OTHER",
        task_id="TASK-HARNESS-001",
        revision=0,
        goal_refs=["G-A"],
        actions=[plan.actions[0]],
    )
    with pytest.raises(RunStoreError) as conflict_exc:
        harness.prepare_plan(principal_a, _scope(["A"]), other_plan, idempotency_key="idem-001")
    assert conflict_exc.value.code == "IDEMPOTENCY_CONFLICT"

    # Authorized user in branch A can load; user in branch C gets RUN_NOT_FOUND (no leak)
    loaded = harness.load_run(principal_a, first.run_id)
    assert loaded.run_id == first.run_id

    principal_c = _principal("acc_c", ["C"])
    with pytest.raises(RunStoreError) as denied_exc:
        harness.load_run(principal_c, first.run_id)
    assert denied_exc.value.code == "RUN_NOT_FOUND"
