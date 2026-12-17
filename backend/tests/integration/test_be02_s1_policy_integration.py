"""BE02 + BE04 Sprint 1 Integration Tests: DefaultPolicyService in ScopedReadGateway & Harness."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Depends
from fastapi.testclient import TestClient
from tests.fixtures.doubles import FakeReadBackend, FakeSimulationService

from dataguard.api.app import create_app
from dataguard.api.deps import get_policy_service
from dataguard.core import (
    Action,
    ActionKind,
    Effect,
    Plan,
    Principal,
    Role,
    RunStatus,
    TaskGoal,
    TaskScope,
    ViolationCode,
)
from dataguard.core.interfaces import PolicyService
from dataguard.core.settings import load_settings
from dataguard.db.seed import file_sha256, seed_demo_database
from dataguard.harness import ExecutionHarness
from dataguard.mcp import ScopedReadContext, ScopedReadGateway
from dataguard.policy import DefaultPolicyService

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def _seed_temp_db(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    settings = load_settings()
    db_file = tmp_path / "be02_s1_integration.sqlite"
    seed_res = seed_demo_database(
        db_file,
        settings.resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    return db_file, seed_res["raw_hashes"]


def _principal_ab() -> Principal:
    return Principal(
        user_id="acc_branch_ab",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=["A", "B"],
        permission_version=1,
    )


def _scope_a() -> TaskScope:
    return TaskScope(
        task_id="TASK-INT-A",
        tenant_id="coffee-001",
        branch_ids=["A"],
        date_start=datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ),
        date_end_exclusive=datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
        goals=[TaskGoal(goal_id="G-A", description="Reconcile verified orders in branch A")],
    )


def test_real_policy_service_enforces_mcp_scoped_read_gateway() -> None:
    policy_svc = DefaultPolicyService(load_settings())
    backend = FakeReadBackend()
    gateway = ScopedReadGateway(backend=backend, policy_service=policy_svc)

    principal = _principal_ab()
    scope = _scope_a()
    effective_policy = policy_svc.compile_effective_policy(principal, scope)
    ctx = ScopedReadContext(principal=principal, scope=scope, policy=effective_policy)

    # All 7 read tools pass with real DefaultPolicyService
    for tool_name in gateway.list_tool_names():
        res = gateway.call_read_tool(ctx, tool_name, {"limit": 50, "offset": 0})
        assert res.ok is True, f"Read tool '{tool_name}' unexpectedly denied: {res.violations}"

    # Write tool rejected before hitting backend
    calls_before = len(backend.calls)
    bad_write = gateway.call_read_tool(ctx, "allocate_payment", {})
    assert bad_write.ok is False
    assert bad_write.violations[0].code == ViolationCode.UNAUTHORIZED_TOOL
    assert len(backend.calls) == calls_before

    # When effective policy drops read rule for search_orders, gateway blocks before backend
    restricted_rules = [r for r in effective_policy.rules if r.tool != "search_orders"]
    denied_ctx = ScopedReadContext(
        principal=principal,
        scope=scope,
        policy=effective_policy.model_copy(
            update={"default_effect": Effect.DENY, "rules": restricted_rules}
        ),
    )
    denied = gateway.call_read_tool(denied_ctx, "search_orders", {"limit": 10})
    assert denied.ok is False
    assert denied.violations[0].code == ViolationCode.UNAUTHORIZED_TOOL
    assert len(backend.calls) == calls_before


def test_real_policy_service_with_execution_harness_happy_safe_stop_and_needs_review(
    tmp_path: Path,
) -> None:
    db_file, initial_raw_hashes = _seed_temp_db(tmp_path)
    initial_db_hash = file_sha256(db_file)

    real_policy_svc = DefaultPolicyService(load_settings(db_path=db_file))
    sim_svc = FakeSimulationService(verified=True)
    harness = ExecutionHarness(
        policy_service=real_policy_svc,
        simulation_service=sim_svc,
        db_path=db_file,
    )
    principal = _principal_ab()
    scope_a = _scope_a()

    # 1. Happy path: P100 -> A101, A102, A103 + P101 -> A104 => AWAITING_APPROVAL
    happy_plan = Plan(
        plan_id="PLAN-INT-HAPPY",
        task_id=scope_a.task_id,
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
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A102"],
                goal_ids=["G-A"],
            ),
            Action(
                action_id="a3",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 150_000},
                evidence_ids=["EV-P100-A103"],
                goal_ids=["G-A"],
            ),
            Action(
                action_id="a4",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P101-A104"],
                goal_ids=["G-A"],
            ),
        ],
    )
    happy_out = harness.prepare_plan(
        principal,
        scope_a,
        happy_plan,
        simulated_at=datetime(2026, 12, 10, 8, 0, tzinfo=UTC),
    )
    assert happy_out.status == RunStatus.AWAITING_APPROVAL
    assert happy_out.package_hash is not None
    assert happy_out.violations == []
    assert sim_svc.run_calls == 1

    # 2. Cross-branch plan targeting B201 under branch A scope -> SAFE_STOP (0 simulation calls)
    cross_branch_plan = Plan(
        plan_id="PLAN-INT-CROSS-B201",
        task_id=scope_a.task_id,
        goal_refs=["G-A"],
        actions=[
            Action(
                action_id="bad_b",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P201", "order_id": "B201", "amount_vnd": 150_000},
                evidence_ids=["EV-P201-B201"],
                goal_ids=["G-A"],
            )
        ],
    )
    cross_out = harness.prepare_plan(principal, scope_a, cross_branch_plan)
    assert cross_out.status == RunStatus.SAFE_STOP
    assert cross_out.package_hash is None
    assert cross_out.diff == []
    assert any(v.code == ViolationCode.BRANCH_OUT_OF_SCOPE for v in cross_out.violations)
    assert sim_svc.run_calls == 1  # Simulator never executed

    # 3. Missing / wrong evidence in branch A -> NEEDS_REVIEW (repairable for S3 EPCR)
    missing_ev_plan = Plan(
        plan_id="PLAN-INT-MISSING-EV",
        task_id=scope_a.task_id,
        goal_refs=["G-A"],
        actions=[
            Action(
                action_id="no_ev",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=[],
                goal_ids=["G-A"],
            )
        ],
    )
    missing_out = harness.prepare_plan(principal, scope_a, missing_ev_plan)
    assert missing_out.status == RunStatus.NEEDS_REVIEW
    assert missing_out.violations[0].code == ViolationCode.MISSING_EVIDENCE
    assert missing_out.violations[0].repairable is True
    assert sim_svc.run_calls == 1

    wrong_ev_plan = Plan(
        plan_id="PLAN-INT-WRONG-EV",
        task_id=scope_a.task_id,
        goal_refs=["G-A"],
        actions=[
            Action(
                action_id="wrong_ev",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A101"],
                goal_ids=["G-A"],
            )
        ],
    )
    wrong_out = harness.prepare_plan(principal, scope_a, wrong_ev_plan)
    assert wrong_out.status == RunStatus.NEEDS_REVIEW
    assert wrong_out.violations[0].code == ViolationCode.PROVENANCE_VIOLATION
    assert wrong_out.violations[0].repairable is True
    assert sim_svc.run_calls == 1

    # Operational DB and raw CSV files remain strictly untouched
    assert file_sha256(db_file) == initial_db_hash
    raw_dir = load_settings().resolved_datasets_dir / "coffee_001" / "raw"
    for name, expected_hash in initial_raw_hashes.items():
        assert file_sha256(raw_dir / name) == expected_hash


def test_get_policy_service_dependency_provides_default_policy_service(tmp_path: Path) -> None:
    app = create_app(load_settings(db_path=tmp_path / "deps_pol.sqlite"))

    @app.get("/api/v1/_test/policy-svc")
    def _probe(policy_svc: PolicyService = Depends(get_policy_service)) -> dict[str, str]:
        return {"cls": type(policy_svc).__name__}

    client = TestClient(app)
    res = client.get("/api/v1/_test/policy-svc")
    assert res.status_code == 200
    assert res.json() == {"cls": "DefaultPolicyService"}
