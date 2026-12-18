"""Tests for ApprovalPackage creation, canonical hashing, and human decision guards (BE-06A)."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from dataguard.core import (
    Action,
    ActionKind,
    DiffType,
    Plan,
    Principal,
    ReadDependency,
    Role,
    RowChange,
    RowChangeOp,
    RunStatus,
    SimulationResult,
    TaskGoal,
    TaskScope,
)
from dataguard.core.settings import load_settings
from dataguard.db.connection import get_connection
from dataguard.db.seed import seed_demo_database
from dataguard.execution import (
    ApprovalManager,
    ExecutionConflictError,
    ExecutionForbiddenError,
    ExecutionNotFoundError,
    ExecutionValidationError,
    compute_approval_package_hash,
)

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
SIM_TIME = datetime(2026, 12, 16, 11, 0, 0, tzinfo=UTC)


def _principal_ab() -> Principal:
    return Principal(
        user_id="acc_branch_ab",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=["A", "B"],
        permission_version=1,
    )


def _principal_mgr_a() -> Principal:
    return Principal(
        user_id="mgr_branch_a",
        tenant_id="coffee-001",
        roles=[Role.APPROVER],
        branch_ids=["A"],
        permission_version=1,
    )


def _principal_c() -> Principal:
    return Principal(
        user_id="acc_branch_c",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=["C"],
        permission_version=1,
    )


def _principal_admin() -> Principal:
    return Principal(
        user_id="admin_coffee",
        tenant_id="coffee-001",
        roles=[Role.ADMIN, Role.APPROVER, Role.REQUESTER],
        branch_ids=["A", "B", "C"],
        permission_version=1,
    )


def _scope(branches: list[str] | None = None) -> TaskScope:
    return TaskScope(
        task_id="TASK-APP-001",
        tenant_id="coffee-001",
        branch_ids=branches or ["A"],
        date_start=datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ),
        date_end_exclusive=datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
        goals=[TaskGoal(goal_id="G1", description="Reconcile verified orders")],
    )


def _plan(branches_hint: str = "A", *, revision: int = 0) -> Plan:
    return Plan(
        plan_id=f"PLAN-{branches_hint}",
        task_id="TASK-APP-001",
        revision=revision,
        goal_refs=["G1"],
        actions=[
            Action(
                action_id="a1",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
                goal_ids=["G1"],
            )
        ],
    )


def _verified_sim(
    plan: Plan,
    *,
    amount_vnd: int = 250_000,
    row_count: int = 1,
    data_version: int = 1,
) -> SimulationResult:
    return SimulationResult(
        verified=True,
        plan_id=plan.plan_id,
        revision=plan.revision,
        diff_type=DiffType.PREDICTED,
        diff=[
            RowChange(
                table="payment_allocations",
                pk="ALLOC-1",
                op=RowChangeOp.INSERT,
                after={
                    "allocation_id": "ALLOC-1",
                    "payment_id": "P100",
                    "order_id": "A101",
                    "amount_vnd": amount_vnd,
                    "status": "Active",
                },
                changed_fields=["payment_id", "order_id", "amount_vnd", "status"],
                action_id="a1",
            ),
            RowChange(
                table="orders",
                pk="A101",
                op=RowChangeOp.UPDATE,
                before={"payment_status": "Pending"},
                after={"payment_status": "Paid"},
                changed_fields=["payment_status"],
                action_id="a1",
            ),
        ],
        read_dependencies=[
            ReadDependency(
                table="orders",
                predicate_key="order_id=A101",
                record_ids=["A101"],
                row_count=row_count,
                fingerprint="fp-orders-a101-v1",
            )
        ],
        snapshot_id="snap-001",
        data_version=data_version,
        simulated_at=SIM_TIME,
    )


def _seed_db(tmp_path: Path, name: str = "approval_test.sqlite") -> Path:
    db_file = tmp_path / name
    seed_demo_database(
        db_file,
        load_settings().resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    return db_file


def test_create_package_requires_verified_non_empty_diff(tmp_path: Path) -> None:
    db_file = _seed_db(tmp_path)
    mgr = ApprovalManager(db_path=db_file, settings=load_settings(db_path=db_file))
    principal = _principal_ab()
    scope = _scope(["A"])
    plan = _plan()

    failed_sim = SimulationResult(
        verified=False,
        plan_id=plan.plan_id,
        revision=plan.revision,
        snapshot_id="snap-fail",
        data_version=1,
        simulated_at=SIM_TIME,
    )
    with pytest.raises(ExecutionValidationError, match="unverified"):
        mgr.create_package("RUN-FAIL", plan, failed_sim, principal, scope)

    empty_sim = SimulationResult(
        verified=True,
        plan_id=plan.plan_id,
        revision=plan.revision,
        diff=[],
        snapshot_id="snap-empty",
        data_version=1,
        simulated_at=SIM_TIME,
    )
    with pytest.raises(ExecutionValidationError, match="empty simulation diff"):
        mgr.create_package("RUN-EMPTY", plan, empty_sim, principal, scope)

    stale_sim = _verified_sim(plan, data_version=99)
    with pytest.raises(ExecutionConflictError, match="data_version drifted"):
        mgr.create_package("RUN-STALE", plan, stale_sim, principal, scope)


def test_canonical_package_hash_sensitivity_and_excludes_decision(tmp_path: Path) -> None:
    db_file = _seed_db(tmp_path)
    mgr = ApprovalManager(db_path=db_file, settings=load_settings(db_path=db_file))
    principal = _principal_ab()
    scope_a = _scope(["A"])
    plan = _plan()

    pkg_a1 = mgr.create_package(
        "RUN-H1", plan, _verified_sim(plan), principal, scope_a, now=SIM_TIME
    )
    pkg_a2 = mgr.create_package(
        "RUN-H1", plan, _verified_sim(plan), principal, scope_a, now=SIM_TIME
    )
    assert pkg_a1.package_hash == pkg_a2.package_hash

    # Mutating diff amount by 1 VND, read_deps count, data_version, or branch_ids -> new hash
    diff_changed = compute_approval_package_hash(
        run_id="RUN-H1",
        plan=plan,
        simulation=_verified_sim(plan, amount_vnd=250_001),
        requester_id=principal.user_id,
        scope=scope_a,
        versions=pkg_a1.versions,
        db_identity=pkg_a1.db_identity,
    )
    assert diff_changed != pkg_a1.package_hash

    deps_changed = compute_approval_package_hash(
        run_id="RUN-H1",
        plan=plan,
        simulation=_verified_sim(plan, row_count=2),
        requester_id=principal.user_id,
        scope=scope_a,
        versions=pkg_a1.versions,
        db_identity=pkg_a1.db_identity,
    )
    assert deps_changed != pkg_a1.package_hash

    ver_changed = compute_approval_package_hash(
        run_id="RUN-H1",
        plan=plan,
        simulation=_verified_sim(plan),
        requester_id=principal.user_id,
        scope=scope_a,
        versions=pkg_a1.versions.model_copy(update={"data_version": 2}),
        db_identity=pkg_a1.db_identity,
    )
    assert ver_changed != pkg_a1.package_hash

    branch_changed = compute_approval_package_hash(
        run_id="RUN-H1",
        plan=plan,
        simulation=_verified_sim(plan),
        requester_id=principal.user_id,
        scope=_scope(["A", "B"]),
        versions=pkg_a1.versions,
        db_identity=pkg_a1.db_identity,
    )
    assert branch_changed != pkg_a1.package_hash

    # Recording an ApprovalDecision must not alter ApprovalPackage.package_hash
    decision = mgr.decide(
        "RUN-H1",
        pkg_a2.package_hash,
        _principal_mgr_a(),
        True,
        "Verified against settlement CSV",
        now=SIM_TIME + timedelta(minutes=1),
    )
    assert decision.package_hash == pkg_a2.package_hash


def test_decide_happy_path_approves_run_without_mutating_domain_tables(tmp_path: Path) -> None:
    db_file = _seed_db(tmp_path)
    mgr = ApprovalManager(db_path=db_file, settings=load_settings(db_path=db_file))
    plan = _plan()
    pkg = mgr.create_package("RUN-OK", plan, _verified_sim(plan), _principal_ab(), _scope(["A"]))

    decision = mgr.decide(
        "RUN-OK",
        pkg.package_hash,
        _principal_mgr_a(),
        approved=True,
        reason="Branch A reconciled cleanly",
    )
    assert decision.approved is True
    assert decision.approver_id == "mgr_branch_a"
    assert decision.package_hash == pkg.package_hash

    conn = get_connection(db_file, read_only=True)
    try:
        run_row = conn.execute(
            "SELECT status FROM workflow_runs WHERE run_id = 'RUN-OK'"
        ).fetchone()
        assert run_row["status"] == RunStatus.APPROVED.value

        # Domain tables must remain completely untouched until separate atomic commit
        alloc_cnt = conn.execute("SELECT COUNT(*) FROM payment_allocations").fetchone()[0]
        assert alloc_cnt == 0
        order_status = conn.execute(
            "SELECT payment_status FROM orders WHERE order_id = 'A101'"
        ).fetchone()[0]
        assert order_status == "Pending"
    finally:
        conn.close()


def test_self_approval_strictly_blocked_for_requester_and_admin(tmp_path: Path) -> None:
    db_file = _seed_db(tmp_path)
    mgr = ApprovalManager(db_path=db_file, settings=load_settings(db_path=db_file))
    plan = _plan()

    # 1. Accountant A cannot approve own run (also lacks approver role)
    pkg_ab = mgr.create_package(
        "RUN-SELF-1", plan, _verified_sim(plan), _principal_ab(), _scope(["A"])
    )
    with pytest.raises(ExecutionForbiddenError):
        mgr.decide("RUN-SELF-1", pkg_ab.package_hash, _principal_ab(), True, "self approve")

    # 2. Admin holds [admin, approver, requester] and [A, B, C], yet CANNOT self-approve own run!
    admin = _principal_admin()
    pkg_admin = mgr.create_package(
        "RUN-SELF-ADMIN", plan, _verified_sim(plan), admin, _scope(["A"])
    )
    with pytest.raises(ExecutionForbiddenError, match="Self-approval is strictly prohibited"):
        mgr.decide("RUN-SELF-ADMIN", pkg_admin.package_hash, admin, True, "admin self approve")

    # Another distinct approver covering A (manager_a) CAN approve admin's branch A run
    dec = mgr.decide("RUN-SELF-ADMIN", pkg_admin.package_hash, _principal_mgr_a(), True, "peer ok")
    assert dec.approved is True


def test_scope_isolation_404_non_leakage_and_role_enforcement(tmp_path: Path) -> None:
    db_file = _seed_db(tmp_path)
    mgr = ApprovalManager(db_path=db_file, settings=load_settings(db_path=db_file))
    plan = _plan()

    # Run spanning branches [A, B]: manager_a only covers [A] -> must get 404 non-leakage
    pkg_ab = mgr.create_package(
        "RUN-SCOPE-AB", plan, _verified_sim(plan), _principal_ab(), _scope(["A", "B"])
    )
    with pytest.raises(ExecutionNotFoundError):
        mgr.decide("RUN-SCOPE-AB", pkg_ab.package_hash, _principal_mgr_a(), True, "partial")

    # Unknown run -> identical 404
    with pytest.raises(ExecutionNotFoundError):
        mgr.decide("RUN-DOES-NOT-EXIST", pkg_ab.package_hash, _principal_mgr_a(), True, "x")

    # Accountant C cannot see or approve branch A/B run -> 404
    with pytest.raises(ExecutionNotFoundError):
        mgr.decide("RUN-SCOPE-AB", pkg_ab.package_hash, _principal_c(), True, "cross")

    # User with branch [C] scope trying on branch [C] run without APPROVER role -> 403
    pkg_c = mgr.create_package(
        "RUN-SCOPE-C", plan, _verified_sim(plan), _principal_c(), _scope(["C"])
    )
    with pytest.raises(ExecutionForbiddenError):
        mgr.decide("RUN-SCOPE-C", pkg_c.package_hash, _principal_c(), True, "requester")


def test_rejection_requires_reason_cas_single_decision_expiry_and_tampered_hash(
    tmp_path: Path,
) -> None:
    db_file = _seed_db(tmp_path)
    mgr = ApprovalManager(
        db_path=db_file,
        settings=load_settings(db_path=db_file),
        approval_ttl_minutes=30,
    )
    plan = _plan()
    pkg_1 = mgr.create_package(
        "RUN-LIFE-1", plan, _verified_sim(plan), _principal_ab(), _scope(["A"]), now=SIM_TIME
    )

    # 1. Rejection without reason -> 422 validation error (status remains AWAITING_APPROVAL)
    with pytest.raises(ExecutionValidationError, match="non-empty reason"):
        mgr.decide(
            "RUN-LIFE-1",
            pkg_1.package_hash,
            _principal_mgr_a(),
            approved=False,
            reason="   ",
            now=SIM_TIME + timedelta(minutes=2),
        )

    # 2. Tampered package_hash -> 409 conflict
    with pytest.raises(ExecutionConflictError, match="does not match"):
        mgr.decide(
            "RUN-LIFE-1",
            "tampered-" + pkg_1.package_hash,
            _principal_mgr_a(),
            approved=True,
            reason="ok",
            now=SIM_TIME + timedelta(minutes=2),
        )

    # 3. Valid rejection transitions run to REJECTED; repeat decision blocked by CAS
    rej = mgr.decide(
        "RUN-LIFE-1",
        pkg_1.package_hash,
        _principal_mgr_a(),
        approved=False,
        reason="Settlement attachment incomplete",
        now=SIM_TIME + timedelta(minutes=3),
    )
    assert rej.approved is False
    with pytest.raises(ExecutionConflictError, match="already been recorded"):
        mgr.decide(
            "RUN-LIFE-1",
            pkg_1.package_hash,
            _principal_mgr_a(),
            approved=True,
            reason="Flip decision",
            now=SIM_TIME + timedelta(minutes=4),
        )

    # 4. Expiry marks package invalidated and refuses approval
    pkg_exp = mgr.create_package(
        "RUN-EXP", plan, _verified_sim(plan), _principal_ab(), _scope(["A"]), now=SIM_TIME
    )
    with pytest.raises(ExecutionConflictError, match="expired"):
        mgr.decide(
            "RUN-EXP",
            pkg_exp.package_hash,
            _principal_mgr_a(),
            approved=True,
            reason="too late",
            now=SIM_TIME + timedelta(minutes=31),
        )

    # 5. Bumping approver permission_version on server rejects stale approver principal
    tmp_cfg = tmp_path / "configs"
    shutil.copytree(load_settings().resolved_config_dir, tmp_cfg)
    custom_settings = load_settings(db_path=db_file, config_dir=tmp_cfg)
    mgr_custom = ApprovalManager(db_path=db_file, settings=custom_settings)
    pkg_pver = mgr_custom.create_package(
        "RUN-PVER", plan, _verified_sim(plan), _principal_ab(), _scope(["A"]), now=SIM_TIME
    )
    cfg_path = tmp_cfg / "demo_accounts.yaml"
    cfg_data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    for acc in cfg_data["accounts"]:
        if acc["user_id"] == "mgr_branch_a":
            acc["permission_version"] = 2
    cfg_path.write_text(yaml.safe_dump(cfg_data, sort_keys=False), encoding="utf-8")

    with pytest.raises(ExecutionForbiddenError, match="permission_version is stale"):
        mgr_custom.decide(
            "RUN-PVER",
            pkg_pver.package_hash,
            _principal_mgr_a(),
            approved=True,
            reason="stale approver",
            now=SIM_TIME + timedelta(minutes=1),
        )
