"""Tests for state drift revalidation, idempotent BEGIN IMMEDIATE commit, and rollback (BE-06B)."""

from __future__ import annotations

import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import yaml

import dataguard.api  # noqa: F401  # Initialize api package before identity/execution (cleaned in BE-07)
from dataguard.core import (
    Action,
    ActionKind,
    CommitReceipt,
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
from dataguard.core.policy_model import EffectivePolicy
from dataguard.core.settings import AppSettings, load_settings
from dataguard.db.connection import get_connection, get_db_identity
from dataguard.db.seed import seed_demo_database
from dataguard.execution import (
    CommitController,
    DefaultExecutionService,
    ExecutionConflictError,
    ExecutionDriftError,
    ExecutionForbiddenError,
    ExecutionRollbackError,
    ExecutionValidationError,
    compute_read_dependency_fingerprint,
)

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
SIM_TIME = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)


class _MutableClock:
    def __init__(self, current: datetime) -> None:
        self.current = current

    def __call__(self) -> datetime:
        return self.current


class SqlDomainTestKernel:
    """Test-only SimulationService that executes real SQL mutations on caller's conn.

    Never opens, commits, or rolls back SQLite transactions directly; relies on caller
    SAVEPOINT / BEGIN IMMEDIATE transaction ownership per SimulationService contract.
    """

    def __init__(
        self,
        *,
        crash_after_inserts: int | None = None,
        mismatch_amount_delta: int = 0,
    ) -> None:
        self.crash_after_inserts = crash_after_inserts
        self.mismatch_amount_delta = mismatch_amount_delta

    def simulate_plan(
        self,
        conn: sqlite3.Connection,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        *,
        simulated_at: datetime,
    ) -> SimulationResult:
        """Simulate plan inside SAVEPOINT, capturing ReadDependency fingerprints and diff."""
        dep_orders = self._capture_dep(conn, table="orders", predicate_key="branch_id=A")
        dep_allocs = self._capture_dep(
            conn, table="payment_allocations", predicate_key="payment_id=P100"
        )
        identity = get_db_identity(conn)

        conn.execute("SAVEPOINT sp_sim_test")
        try:
            diff = self._apply_plan_sql(
                conn,
                plan=plan,
                scope=scope,
                timestamp=simulated_at,
                amount_delta=0,
                crash_after=None,
            )
        finally:
            conn.execute("ROLLBACK TO SAVEPOINT sp_sim_test")
            conn.execute("RELEASE SAVEPOINT sp_sim_test")

        return SimulationResult(
            verified=True,
            plan_id=plan.plan_id,
            revision=plan.revision,
            diff_type=DiffType.PREDICTED,
            diff=diff,
            read_dependencies=[dep_orders, dep_allocs],
            snapshot_id=f"snap-{identity['db_id']}",
            data_version=int(identity["data_version"]),
            simulated_at=simulated_at,
        )

    def execute_plan(
        self,
        conn: sqlite3.Connection,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        *,
        simulated_at: datetime,
    ) -> SimulationResult:
        """Execute domain SQL inside caller transaction without commit/rollback."""
        dep_orders = self._capture_dep(conn, table="orders", predicate_key="branch_id=A")
        dep_allocs = self._capture_dep(
            conn, table="payment_allocations", predicate_key="payment_id=P100"
        )
        identity = get_db_identity(conn)

        diff = self._apply_plan_sql(
            conn,
            plan=plan,
            scope=scope,
            timestamp=simulated_at,
            amount_delta=self.mismatch_amount_delta,
            crash_after=self.crash_after_inserts,
        )
        return SimulationResult(
            verified=True,
            plan_id=plan.plan_id,
            revision=plan.revision,
            diff_type=DiffType.COMMITTED,
            diff=diff,
            read_dependencies=[dep_orders, dep_allocs],
            snapshot_id=f"exec-{identity['db_id']}",
            data_version=int(identity["data_version"]),
            simulated_at=simulated_at,
        )

    @staticmethod
    def _capture_dep(
        conn: sqlite3.Connection,
        *,
        table: str,
        predicate_key: str,
    ) -> ReadDependency:
        stub = ReadDependency(
            table=table,
            predicate_key=predicate_key,
            record_ids=[],
            row_count=0,
            fingerprint="placeholder",
        )
        count, ids, fp = compute_read_dependency_fingerprint(conn, stub)
        return ReadDependency(
            table=table,
            predicate_key=predicate_key,
            record_ids=ids,
            row_count=count,
            fingerprint=fp,
        )

    @staticmethod
    def _apply_plan_sql(
        conn: sqlite3.Connection,
        *,
        plan: Plan,
        scope: TaskScope,
        timestamp: datetime,
        amount_delta: int,
        crash_after: int | None,
    ) -> list[RowChange]:
        changes: list[RowChange] = []
        inserts = 0
        for idx, action in enumerate(plan.topological_order()):
            if action.kind != ActionKind.WRITE or action.tool != "allocate_payment":
                continue

            if crash_after is not None and inserts >= crash_after:
                raise RuntimeError(
                    f"Simulated handler failure before allocation #{inserts + 1}."
                )

            payment_id = str(action.args["payment_id"])
            order_id = str(action.args["order_id"])
            # Apply delta only to the first write action when testing 1-VND diff mismatch
            delta = amount_delta if idx == 0 else 0
            amount_vnd = int(action.args["amount_vnd"]) + delta
            alloc_id = f"ALLOC-{plan.plan_id}-{action.action_id}"
            ev_id = action.evidence_ids[0]
            idem_key = f"{plan.plan_id}:{action.action_id}"
            ts_str = timestamp.isoformat()

            conn.execute(
                """
                INSERT INTO payment_allocations (
                    allocation_id, tenant_id, payment_id, order_id, amount_vnd,
                    evidence_id, idempotency_key, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Active', ?)
                """,
                (
                    alloc_id,
                    scope.tenant_id,
                    payment_id,
                    order_id,
                    amount_vnd,
                    ev_id,
                    idem_key,
                    ts_str,
                ),
            )
            inserts += 1

            changes.append(
                RowChange(
                    table="payment_allocations",
                    pk=alloc_id,
                    op=RowChangeOp.INSERT,
                    before=None,
                    after={
                        "allocation_id": alloc_id,
                        "tenant_id": scope.tenant_id,
                        "payment_id": payment_id,
                        "order_id": order_id,
                        "amount_vnd": amount_vnd,
                        "evidence_id": ev_id,
                        "status": "Active",
                    },
                    changed_fields=[
                        "allocation_id",
                        "tenant_id",
                        "payment_id",
                        "order_id",
                        "amount_vnd",
                        "evidence_id",
                        "status",
                    ],
                    action_id=action.action_id,
                )
            )

            order_row = conn.execute(
                "SELECT payment_status, row_version FROM orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            assert order_row is not None
            before_status = str(order_row["payment_status"])
            before_ver = int(order_row["row_version"])
            conn.execute(
                "UPDATE orders SET payment_status = 'Paid', row_version = ?, "
                "updated_at = ? WHERE order_id = ?",
                (before_ver + 1, ts_str, order_id),
            )
            changes.append(
                RowChange(
                    table="orders",
                    pk=order_id,
                    op=RowChangeOp.UPDATE,
                    before={"payment_status": before_status, "row_version": before_ver},
                    after={"payment_status": "Paid", "row_version": before_ver + 1},
                    changed_fields=["payment_status", "row_version", "updated_at"],
                    action_id=action.action_id,
                )
            )

        return changes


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


def _scope_a() -> TaskScope:
    return TaskScope(
        task_id="TASK-COMMIT-001",
        tenant_id="coffee-001",
        branch_ids=["A"],
        date_start=datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ),
        date_end_exclusive=datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
        goals=[TaskGoal(goal_id="G1", description="Allocate verified branch A orders")],
    )


def _three_order_plan() -> Plan:
    return Plan(
        plan_id="PLAN-A-3",
        task_id="TASK-COMMIT-001",
        revision=0,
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
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A102"],
                depends_on=["a1"],
                goal_ids=["G1"],
            ),
            Action(
                action_id="a3",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 150_000},
                evidence_ids=["EV-P100-A103"],
                depends_on=["a2"],
                goal_ids=["G1"],
            ),
        ],
    )


def _seed_env(
    tmp_path: Path,
    name: str = "commit_test.sqlite",
) -> tuple[Path, AppSettings, Path]:
    base_settings = load_settings()
    cfg_dir = tmp_path / "configs"
    shutil.copytree(base_settings.resolved_config_dir, cfg_dir)
    db_file = tmp_path / name
    settings = AppSettings(
        db_path=db_file,
        config_dir=cfg_dir,
        datasets_dir=base_settings.resolved_datasets_dir,
    )
    seed_demo_database(
        db_file,
        settings.resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    return db_file, settings, cfg_dir


def _prepare_approved_run(
    db_file: Path,
    settings: AppSettings,
    *,
    run_id: str,
    kernel: SqlDomainTestKernel,
    clock: _MutableClock,
    approve: bool = True,
    plan: Plan | None = None,
) -> tuple[DefaultExecutionService, str]:
    svc = DefaultExecutionService(
        db_path=db_file,
        simulation_service=kernel,
        settings=settings,
        clock=clock,
    )
    requester = _principal_ab()
    approver = _principal_mgr_a()
    scope = _scope_a()
    plan_to_run = plan or _three_order_plan()

    from dataguard.policy import DefaultPolicyService

    policy = DefaultPolicyService(settings).compile_effective_policy(requester, scope)
    conn = get_connection(db_file)
    try:
        sim = kernel.simulate_plan(
            conn, plan_to_run, policy, requester, scope, simulated_at=SIM_TIME
        )
    finally:
        conn.close()

    pkg = svc.create_package(run_id, plan_to_run, sim, requester, scope)
    if approve:
        svc.decide(run_id, pkg.package_hash, approver, True, "Approved after diff inspection.")
    return svc, pkg.package_hash


def _count_allocations(db_file: Path) -> int:
    conn = get_connection(db_file, read_only=True)
    try:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM payment_allocations").fetchone()
        return int(row["cnt"])
    finally:
        conn.close()


def _order_statuses(db_file: Path, order_ids: list[str]) -> dict[str, str]:
    conn = get_connection(db_file, read_only=True)
    try:
        placeholders = ", ".join("?" for _ in order_ids)
        rows = conn.execute(
            f"SELECT order_id, payment_status FROM orders WHERE order_id IN ({placeholders})",
            order_ids,
        ).fetchall()
        return {str(r["order_id"]): str(r["payment_status"]) for r in rows}
    finally:
        conn.close()


def _run_status(db_file: Path, run_id: str) -> str:
    conn = get_connection(db_file, read_only=True)
    try:
        row = conn.execute(
            "SELECT status FROM workflow_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        return str(row["status"])
    finally:
        conn.close()


def test_happy_path_atomic_commit_updates_domain_version_receipt_and_audit(
    tmp_path: Path,
) -> None:
    db_file, settings, _ = _seed_env(tmp_path)
    clock = _MutableClock(SIM_TIME)
    kernel = SqlDomainTestKernel()
    svc, pkg_hash = _prepare_approved_run(
        db_file, settings, run_id="RUN-HAPPY-01", kernel=kernel, clock=clock
    )

    # Snapshot source_records hash before commit to prove source immutability
    conn = get_connection(db_file, read_only=True)
    try:
        sources_before = [
            dict(r)
            for r in conn.execute("SELECT * FROM source_records ORDER BY source_record_id")
        ]
        ver_before = int(get_db_identity(conn)["data_version"])
    finally:
        conn.close()
    assert ver_before == 1
    assert _count_allocations(db_file) == 0

    receipt = svc.commit("RUN-HAPPY-01", pkg_hash, _principal_ab(), "idem-happy-01")
    assert isinstance(receipt, CommitReceipt)
    assert receipt.status == RunStatus.COMMITTED
    assert receipt.data_version_before == 1
    assert receipt.data_version_after == 2
    assert receipt.committed_by == "acc_branch_ab"
    assert len(receipt.committed_diff) == 6  # 3 inserts + 3 order status updates

    assert _count_allocations(db_file) == 3
    assert _order_statuses(db_file, ["A101", "A102", "A103"]) == {
        "A101": "Paid",
        "A102": "Paid",
        "A103": "Paid",
    }
    assert _run_status(db_file, "RUN-HAPPY-01") == RunStatus.COMMITTED.value

    conn = get_connection(db_file, read_only=True)
    try:
        assert int(get_db_identity(conn)["data_version"]) == 2
        sources_after = [
            dict(r)
            for r in conn.execute("SELECT * FROM source_records ORDER BY source_record_id")
        ]
        assert sources_after == sources_before
        audit_row = conn.execute(
            "SELECT event_type, event_hash FROM audit_events WHERE run_id = ? "
            "ORDER BY seq DESC LIMIT 1",
            ("RUN-HAPPY-01",),
        ).fetchone()
        assert audit_row is not None
        assert audit_row["event_type"] == "COMMIT_SUCCEEDED"
        assert audit_row["event_hash"] == receipt.audit_head_hash
    finally:
        conn.close()


def test_idempotent_repeat_commit_and_key_conflict(tmp_path: Path) -> None:
    db_file, settings, _ = _seed_env(tmp_path)
    clock = _MutableClock(SIM_TIME)
    kernel = SqlDomainTestKernel()
    svc, pkg_hash_1 = _prepare_approved_run(
        db_file, settings, run_id="RUN-IDEM-01", kernel=kernel, clock=clock
    )

    r1 = svc.commit("RUN-IDEM-01", pkg_hash_1, _principal_ab(), "idem-key-1")
    r2 = svc.commit("RUN-IDEM-01", pkg_hash_1, _principal_ab(), "idem-key-1")
    r3 = svc.commit("RUN-IDEM-01", pkg_hash_1, _principal_ab(), "idem-key-1")

    assert r2 == r1
    assert r3 == r1
    assert _count_allocations(db_file) == 3

    # Committing same already-committed package with a new key is rejected
    with pytest.raises(ExecutionConflictError, match="already been committed"):
        svc.commit("RUN-IDEM-01", pkg_hash_1, _principal_ab(), "idem-key-different")

    # Blank Idempotency-Key fails validation
    with pytest.raises(ExecutionValidationError, match="Idempotency-Key"):
        svc.commit("RUN-IDEM-01", pkg_hash_1, _principal_ab(), "   ")

    # Prepare a second run (P101 -> A104) and reuse idem-key-1 -> payload mismatch 409 conflict
    plan_2 = Plan(
        plan_id="PLAN-A4-RUN2",
        task_id="TASK-COMMIT-001",
        revision=0,
        goal_refs=["G1"],
        actions=[
            Action(
                action_id="b1",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P101-A104"],
                goal_ids=["G1"],
            )
        ],
    )
    svc2, pkg_hash_2 = _prepare_approved_run(
        db_file, settings, run_id="RUN-IDEM-02", kernel=kernel, clock=clock, plan=plan_2
    )
    with pytest.raises(ExecutionConflictError, match="different commit payload"):
        svc2.commit("RUN-IDEM-02", pkg_hash_2, _principal_ab(), "idem-key-1")


def test_commit_rejects_unapproved_rejected_expired_and_tampered_hash(
    tmp_path: Path,
) -> None:
    db_file, settings, _ = _seed_env(tmp_path)
    clock = _MutableClock(SIM_TIME)
    kernel = SqlDomainTestKernel()

    # 1. Unapproved (AWAITING_APPROVAL)
    svc1, h1 = _prepare_approved_run(
        db_file, settings, run_id="RUN-UNAPP", kernel=kernel, clock=clock, approve=False
    )
    with pytest.raises(ExecutionConflictError):
        svc1.commit("RUN-UNAPP", h1, _principal_ab(), "idem-unapp")

    # 2. Tampered package hash
    with pytest.raises(ExecutionConflictError, match="does not match"):
        svc1.commit("RUN-UNAPP", "deadbeef" * 8, _principal_ab(), "idem-badhash")

    # 3. Rejected
    svc1.decide("RUN-UNAPP", h1, _principal_mgr_a(), False, "Amount needs recheck.")
    with pytest.raises(ExecutionConflictError, match="REJECTED"):
        svc1.commit("RUN-UNAPP", h1, _principal_ab(), "idem-rejected")

    # 4. Expired
    svc2, h2 = _prepare_approved_run(
        db_file, settings, run_id="RUN-EXP", kernel=kernel, clock=clock, approve=True
    )
    clock.current = SIM_TIME + timedelta(hours=13)
    with pytest.raises(ExecutionConflictError, match="expired"):
        svc2.commit("RUN-EXP", h2, _principal_ab(), "idem-exp")

    assert _count_allocations(db_file) == 0


def test_drift_detection_version_bump_phantom_row_evidence_revoke_and_approver_change(
    tmp_path: Path,
) -> None:
    # 4a: Out-of-band system_state.data_version bump
    db_a, settings_a, _ = _seed_env(tmp_path / "case_a", "a.sqlite")
    clock_a = _MutableClock(SIM_TIME)
    svc_a, hash_a = _prepare_approved_run(
        db_a, settings_a, run_id="RUN-DRIFT-VER", kernel=SqlDomainTestKernel(), clock=clock_a
    )
    conn = get_connection(db_a)
    try:
        conn.execute("UPDATE system_state SET data_version = 2 WHERE id = 1")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(ExecutionDriftError) as exc_a:
        svc_a.commit("RUN-DRIFT-VER", hash_a, _principal_ab(), "idem-drift-ver")
    assert exc_a.value.status == RunStatus.DRIFTED
    assert _run_status(db_a, "RUN-DRIFT-VER") == RunStatus.DRIFTED.value
    assert _count_allocations(db_a) == 0

    # 4b: Phantom row insert matching ReadDependency predicate WITHOUT bumping data_version
    db_b, settings_b, _ = _seed_env(tmp_path / "case_b", "b.sqlite")
    clock_b = _MutableClock(SIM_TIME)
    svc_b, hash_b = _prepare_approved_run(
        db_b, settings_b, run_id="RUN-DRIFT-PHANTOM", kernel=SqlDomainTestKernel(), clock=clock_b
    )
    conn = get_connection(db_b)
    try:
        conn.execute(
            """
            INSERT INTO payment_allocations (
                allocation_id, tenant_id, payment_id, order_id, amount_vnd,
                evidence_id, idempotency_key, status, created_at
            ) VALUES (
                'ALLOC-PHANTOM', 'coffee-001', 'P100', 'A104', 50000,
                'EV-P101-A104', 'out-of-band-phantom', 'Active', '2026-12-16T12:05:00+00:00'
            )
            """
        )
        conn.commit()
        assert int(get_db_identity(conn)["data_version"]) == 1  # version NOT bumped!
    finally:
        conn.close()

    with pytest.raises(ExecutionDriftError, match="ReadDependency drifted"):
        svc_b.commit("RUN-DRIFT-PHANTOM", hash_b, _principal_ab(), "idem-drift-phantom")
    assert _run_status(db_b, "RUN-DRIFT-PHANTOM") == RunStatus.DRIFTED.value
    assert _count_allocations(db_b) == 1  # only the out-of-band phantom row exists

    # 4c: Trusted reversal / evidence revocation after approval
    db_c, settings_c, _ = _seed_env(tmp_path / "case_c", "c.sqlite")
    clock_c = _MutableClock(SIM_TIME)
    svc_c, hash_c = _prepare_approved_run(
        db_c, settings_c, run_id="RUN-DRIFT-REV", kernel=SqlDomainTestKernel(), clock=clock_c
    )
    conn = get_connection(db_c)
    try:
        conn.execute("UPDATE evidence SET revoked = 1 WHERE evidence_id = 'EV-P100-A101'")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(ExecutionDriftError, match="revoked"):
        svc_c.commit("RUN-DRIFT-REV", hash_c, _principal_ab(), "idem-drift-rev")
    assert _run_status(db_c, "RUN-DRIFT-REV") == RunStatus.DRIFTED.value
    assert _count_allocations(db_c) == 0

    # 4d: Approver permission_version bumped after approval before commit -> 403 Forbidden
    db_d, settings_d, cfg_d = _seed_env(tmp_path / "case_d", "d.sqlite")
    clock_d = _MutableClock(SIM_TIME)
    svc_d, hash_d = _prepare_approved_run(
        db_d, settings_d, run_id="RUN-AUTH-PERM", kernel=SqlDomainTestKernel(), clock=clock_d
    )
    accounts_path = cfg_d / "demo_accounts.yaml"
    accounts_data = yaml.safe_load(accounts_path.read_text(encoding="utf-8"))
    for acc in accounts_data["accounts"]:
        if acc["user_id"] == "mgr_branch_a":
            acc["permission_version"] = int(acc["permission_version"]) + 1
    accounts_path.write_text(yaml.safe_dump(accounts_data), encoding="utf-8")

    fresh_ctrl = CommitController(
        db_path=db_d,
        simulation_service=SqlDomainTestKernel(),
        settings=settings_d,
        clock=clock_d,
    )
    with pytest.raises(ExecutionForbiddenError, match="permission_version"):
        fresh_ctrl.commit("RUN-AUTH-PERM", hash_d, _principal_ab(), "idem-auth-perm")
    assert _count_allocations(db_d) == 0


def test_mid_transaction_handler_failure_and_diff_mismatch_trigger_full_rollback(
    tmp_path: Path,
) -> None:
    # 5a: Crash after writing 2 allocations -> rows 1 & 2 rolled back completely!
    db_crash, settings_crash, _ = _seed_env(tmp_path / "crash", "crash.sqlite")
    clock_crash = _MutableClock(SIM_TIME)
    crashing_kernel = SqlDomainTestKernel(crash_after_inserts=2)
    svc_crash, hash_crash = _prepare_approved_run(
        db_crash,
        settings_crash,
        run_id="RUN-CRASH-01",
        kernel=crashing_kernel,
        clock=clock_crash,
    )

    with pytest.raises(ExecutionRollbackError, match="rolled back"):
        svc_crash.commit("RUN-CRASH-01", hash_crash, _principal_ab(), "idem-crash")

    assert _count_allocations(db_crash) == 0
    assert _order_statuses(db_crash, ["A101", "A102", "A103"]) == {
        "A101": "Pending",
        "A102": "Pending",
        "A103": "Pending",
    }
    assert _run_status(db_crash, "RUN-CRASH-01") == RunStatus.ROLLED_BACK.value
    conn = get_connection(db_crash, read_only=True)
    try:
        assert int(get_db_identity(conn)["data_version"]) == 1
        evt = conn.execute(
            "SELECT event_type FROM audit_events WHERE run_id = ? ORDER BY seq DESC LIMIT 1",
            ("RUN-CRASH-01",),
        ).fetchone()
        assert evt is not None and evt["event_type"] == "COMMIT_ROLLED_BACK"
    finally:
        conn.close()

    # 5b: Actual execution differs by 1 VND from pre-approved diff_hash -> full rollback!
    db_diff, settings_diff, _ = _seed_env(tmp_path / "diff", "diff.sqlite")
    clock_diff = _MutableClock(SIM_TIME)
    skewed_kernel = SqlDomainTestKernel(mismatch_amount_delta=1)
    svc_diff, hash_diff = _prepare_approved_run(
        db_diff,
        settings_diff,
        run_id="RUN-DIFF-01",
        kernel=skewed_kernel,
        clock=clock_diff,
    )

    with pytest.raises(ExecutionRollbackError, match="mismatched"):
        svc_diff.commit("RUN-DIFF-01", hash_diff, _principal_ab(), "idem-diff-mismatch")

    assert _count_allocations(db_diff) == 0
    assert _order_statuses(db_diff, ["A101", "A102", "A103"]) == {
        "A101": "Pending",
        "A102": "Pending",
        "A103": "Pending",
    }
    assert _run_status(db_diff, "RUN-DIFF-01") == RunStatus.ROLLED_BACK.value
    conn = get_connection(db_diff, read_only=True)
    try:
        assert int(get_db_identity(conn)["data_version"]) == 1
    finally:
        conn.close()


def test_concurrent_duplicate_commits_preserve_single_allocation_guarantee(
    tmp_path: Path,
) -> None:
    # 6a: 4 concurrent commits with the SAME Idempotency-Key -> all 4 get exact same receipt
    db_same, settings_same, _ = _seed_env(tmp_path / "conc_same", "concurrent_same.sqlite")
    clock_same = _MutableClock(SIM_TIME)
    svc_same, hash_same = _prepare_approved_run(
        db_same,
        settings_same,
        run_id="RUN-CONC-SAME",
        kernel=SqlDomainTestKernel(),
        clock=clock_same,
    )

    def _run_same(_idx: int) -> CommitReceipt:
        return svc_same.commit("RUN-CONC-SAME", hash_same, _principal_ab(), "idem-conc-same")

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(_run_same, range(4)))

    assert len(receipts) == 4
    assert len({r.receipt_id for r in receipts}) == 1
    assert len({r.audit_head_hash for r in receipts}) == 1
    assert _count_allocations(db_same) == 3

    # 6b: 4 concurrent commits with DIFFERENT Idempotency-Keys -> 1 winner, 3 conflicts
    db_diff, settings_diff, _ = _seed_env(tmp_path / "conc_diff", "concurrent_diff.sqlite")
    clock_diff = _MutableClock(SIM_TIME)
    svc_diff, hash_diff = _prepare_approved_run(
        db_diff,
        settings_diff,
        run_id="RUN-CONC-DIFF",
        kernel=SqlDomainTestKernel(),
        clock=clock_diff,
    )

    def _run_diff(idx: int) -> tuple[str, Any]:
        try:
            receipt = svc_diff.commit(
                "RUN-CONC-DIFF",
                hash_diff,
                _principal_ab(),
                f"idem-conc-unique-{idx}",
            )
            return ("ok", receipt)
        except ExecutionConflictError as exc:
            return ("conflict", str(exc))

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(_run_diff, range(4)))

    successes = [payload for tag, payload in outcomes if tag == "ok"]
    conflicts = [payload for tag, payload in outcomes if tag == "conflict"]
    assert len(successes) == 1
    assert len(conflicts) == 3
    assert _count_allocations(db_diff) == 3
    conn = get_connection(db_diff, read_only=True)
    try:
        assert int(get_db_identity(conn)["data_version"]) == 2
    finally:
        conn.close()
