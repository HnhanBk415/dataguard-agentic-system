"""BE-14 Sprint 4 execution, concurrency, and security regression suite (12 P0 groups)."""

from __future__ import annotations

import ast
import base64
import json
import re
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import yaml
from fastapi.testclient import TestClient

import dataguard.simulation as sim_pkg
from dataguard.api.app import create_app
from dataguard.audit import AuditTrailService, verify_audit_chain
from dataguard.core import (
    Action,
    ActionKind,
    ApprovalDecision,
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
    sha256_canonical,
    utc_now,
)
from dataguard.core.policy_model import CumulativeBudget, EffectivePolicy, SmtStatus
from dataguard.core.settings import AppSettings, load_settings
from dataguard.db.connection import get_connection, get_db_identity
from dataguard.db.seed import seed_demo_database
from dataguard.execution import (
    DefaultExecutionService,
    ExecutionConflictError,
    ExecutionDriftError,
    ExecutionForbiddenError,
    ExecutionRollbackError,
    compute_approval_package_hash,
    compute_read_dependency_fingerprint,
)
from dataguard.harness.prepare import ExecutionHarness
from dataguard.identity import SessionManager
from dataguard.policy import (
    DefaultPolicyService,
    PolicyCompiler,
    PolicyEscalationError,
    compare_policy,
    evaluate_policy_rules,
)

DEMO_PASSWORD = "dataguard-demo-2026"
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
BASE_TIME = datetime(2026, 12, 16, 15, 0, 0, tzinfo=UTC)


class _Clock:
    def __init__(self, current: datetime) -> None:
        self.current = current

    def __call__(self) -> datetime:
        return self.current


class _SecuritySqlDomainKernel:
    """Test-only SimulationService exercising real SQLite writes without tx ownership."""

    def __init__(
        self,
        *,
        crash_after_inserts: int | None = None,
        mismatch_delta_vnd: int = 0,
        append_extra_row_change: bool = False,
    ) -> None:
        self.crash_after_inserts = crash_after_inserts
        self.mismatch_delta_vnd = mismatch_delta_vnd
        self.append_extra_row_change = append_extra_row_change

    def run(
        self,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        *,
        db_path: str,
        simulated_at: datetime | None = None,
    ) -> SimulationResult:
        source_conn = get_connection(Path(db_path), read_only=True)
        mem_conn = sqlite3.connect(":memory:")
        mem_conn.row_factory = sqlite3.Row
        try:
            source_conn.backup(mem_conn)
            ts = simulated_at or BASE_TIME
            return self.simulate_plan(
                mem_conn, plan, policy, principal, scope, simulated_at=ts
            )
        finally:
            mem_conn.close()
            source_conn.close()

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
        dep_orders = self._dep(conn, "orders", f"branch_id={scope.branch_ids[0]}")
        dep_allocs = self._dep(conn, "payment_allocations", "all")
        identity = get_db_identity(conn)
        conn.execute("SAVEPOINT sp_be14_sim")
        try:
            diff = self._apply(
                conn,
                plan=plan,
                scope=scope,
                ts=simulated_at,
                delta=0,
                crash_after=None,
                extra_row=False,
            )
        finally:
            conn.execute("ROLLBACK TO SAVEPOINT sp_be14_sim")
            conn.execute("RELEASE SAVEPOINT sp_be14_sim")

        return SimulationResult(
            verified=True,
            plan_id=plan.plan_id,
            revision=plan.revision,
            diff_type=DiffType.PREDICTED,
            diff=diff,
            read_dependencies=[dep_orders, dep_allocs],
            snapshot_id=f"sim-{identity['db_id']}",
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
        identity = get_db_identity(conn)
        diff = self._apply(
            conn,
            plan=plan,
            scope=scope,
            ts=simulated_at,
            delta=self.mismatch_delta_vnd,
            crash_after=self.crash_after_inserts,
            extra_row=self.append_extra_row_change,
        )
        return SimulationResult(
            verified=True,
            plan_id=plan.plan_id,
            revision=plan.revision,
            diff_type=DiffType.COMMITTED,
            diff=diff,
            read_dependencies=[],
            snapshot_id=f"exec-{identity['db_id']}",
            data_version=int(identity["data_version"]),
            simulated_at=simulated_at,
        )

    @staticmethod
    def _dep(conn: sqlite3.Connection, table: str, predicate: str) -> ReadDependency:
        stub = ReadDependency(
            table=table,
            predicate_key=predicate,
            record_ids=[],
            row_count=0,
            fingerprint="stub",
        )
        cnt, ids, fp = compute_read_dependency_fingerprint(conn, stub)
        return ReadDependency(
            table=table,
            predicate_key=predicate,
            record_ids=ids,
            row_count=cnt,
            fingerprint=fp,
        )

    @staticmethod
    def _apply(
        conn: sqlite3.Connection,
        *,
        plan: Plan,
        scope: TaskScope,
        ts: datetime,
        delta: int,
        crash_after: int | None,
        extra_row: bool,
    ) -> list[RowChange]:
        changes: list[RowChange] = []
        inserts = 0
        for idx, action in enumerate(plan.topological_order()):
            if action.kind != ActionKind.WRITE or action.tool != "allocate_payment":
                continue
            if crash_after is not None and inserts >= crash_after:
                raise RuntimeError(f"Injected crash after {inserts} domain inserts.")

            pid = str(action.args["payment_id"])
            oid = str(action.args["order_id"])
            amt = int(action.args["amount_vnd"]) + (delta if idx == 0 else 0)
            alloc_id = f"ALLOC-{plan.plan_id}-r{plan.revision}-{action.action_id}"
            ev_id = action.evidence_ids[0]
            ts_str = ts.isoformat()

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
                    pid,
                    oid,
                    amt,
                    ev_id,
                    f"{plan.plan_id}:r{plan.revision}:{action.action_id}",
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
                        "payment_id": pid,
                        "order_id": oid,
                        "amount_vnd": amt,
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

            orow = conn.execute(
                "SELECT payment_status, row_version FROM orders WHERE order_id = ?",
                (oid,),
            ).fetchone()
            assert orow is not None
            conn.execute(
                "UPDATE orders SET payment_status = 'Paid', row_version = ?, "
                "updated_at = ? WHERE order_id = ?",
                (int(orow["row_version"]) + 1, ts_str, oid),
            )
            changes.append(
                RowChange(
                    table="orders",
                    pk=oid,
                    op=RowChangeOp.UPDATE,
                    before={
                        "payment_status": str(orow["payment_status"]),
                        "row_version": int(orow["row_version"]),
                    },
                    after={
                        "payment_status": "Paid",
                        "row_version": int(orow["row_version"]) + 1,
                    },
                    changed_fields=["payment_status", "row_version", "updated_at"],
                    action_id=action.action_id,
                )
            )

        if extra_row:
            changes.append(
                RowChange(
                    table="orders",
                    pk="A101",
                    op=RowChangeOp.UPDATE,
                    before={"payment_status": "Paid"},
                    after={"payment_status": "Review"},
                    changed_fields=["payment_status"],
                    action_id="rogue_extra",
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
        task_id="TASK-SEC-001",
        tenant_id="coffee-001",
        branch_ids=branches or ["A"],
        date_start=datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ),
        date_end_exclusive=datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
        goals=[TaskGoal(goal_id="G1", description="Reconcile verified branch orders")],
    )


def _full_800k_plan(plan_id: str = "PLAN-800K", revision: int = 0) -> Plan:
    return Plan(
        plan_id=plan_id,
        task_id="TASK-SEC-001",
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
            Action(
                action_id="a4",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P101-A104"],
                depends_on=["a3"],
                goal_ids=["G1"],
            ),
        ],
    )


def _single_a104_plan(plan_id: str = "PLAN-A104") -> Plan:
    return Plan(
        plan_id=plan_id,
        task_id="TASK-SEC-001",
        revision=0,
        goal_refs=["G1"],
        actions=[
            Action(
                action_id="a4",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P101-A104"],
                goal_ids=["G1"],
            )
        ],
    )


def _seed_isolated_env(
    tmp_path: Path,
    name: str = "be14.sqlite",
) -> tuple[Path, AppSettings, Path]:
    base = load_settings()
    cfg_dir = tmp_path / "configs"
    shutil.copytree(base.resolved_config_dir, cfg_dir)
    db_file = tmp_path / name
    settings = AppSettings(
        db_path=db_file,
        config_dir=cfg_dir,
        datasets_dir=base.resolved_datasets_dir,
    )
    seed_demo_database(
        db_file,
        settings.resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    return db_file, settings, cfg_dir


def _domain_snapshot_hash(db_file: Path) -> str:
    conn = get_connection(db_file, read_only=True)
    try:
        tables = (
            ("orders", "order_id"),
            ("payments", "payment_id"),
            ("payment_allocations", "allocation_id"),
            ("review_cases", "case_id"),
            ("source_records", "source_record_id"),
        )
        snap = {}
        for tbl, pk in tables:
            rows = conn.execute(f'SELECT * FROM "{tbl}" ORDER BY "{pk}" ASC').fetchall()
            snap[tbl] = [dict(r) for r in rows]
        return sha256_canonical(snap)
    finally:
        conn.close()


def _prepare_and_package(
    db_file: Path,
    settings: AppSettings,
    *,
    run_id: str,
    plan: Plan,
    requester: Principal,
    scope: TaskScope,
    kernel: _SecuritySqlDomainKernel,
    clock: _Clock,
) -> tuple[DefaultExecutionService, str]:
    svc = DefaultExecutionService(
        db_path=db_file,
        simulation_service=kernel,
        settings=settings,
        clock=clock,
    )
    policy = DefaultPolicyService(settings).compile_effective_policy(requester, scope)
    conn = get_connection(db_file)
    try:
        sim = kernel.simulate_plan(conn, plan, policy, requester, scope, simulated_at=clock())
    finally:
        conn.close()
    pkg = svc.create_package(run_id, plan, sim, requester, scope)
    return svc, pkg.package_hash


def _assert_no_secrets(text: str, settings: AppSettings) -> None:
    lowered = text.lower()
    assert settings.session_secret.lower() not in lowered
    assert "password_sha256" not in lowered
    assert "traceback (most recent call last)" not in lowered


def _login(client: TestClient, username: str) -> str:
    res = client.post("/api/v1/session", json={"username": username, "password": DEMO_PASSWORD})
    assert res.status_code == 200
    return str(res.json()["access_token"])


def test_group_01_auth_secret_hygiene_and_token_matrix(tmp_path: Path) -> None:
    db_file, settings, cfg_dir = _seed_isolated_env(tmp_path)
    raw_accounts = yaml.safe_load((cfg_dir / "demo_accounts.yaml").read_text(encoding="utf-8"))
    assert raw_accounts.get("demo_only") is True

    app = create_app(settings)
    client = TestClient(app)

    # Bad login & forged fields do not leak secrets
    r_bad = client.post("/api/v1/session", json={"username": "accountant_a", "password": "wrong"})
    assert r_bad.status_code == 401
    _assert_no_secrets(r_bad.text, settings)

    r_forged = client.post(
        "/api/v1/session",
        json={"username": "accountant_a", "password": DEMO_PASSWORD, "roles": ["admin"]},
    )
    assert r_forged.status_code == 422
    _assert_no_secrets(r_forged.text, settings)

    r_ok = client.post(
        "/api/v1/session",
        json={"username": "accountant_a", "password": DEMO_PASSWORD},
    )
    assert r_ok.status_code == 200
    _assert_no_secrets(r_ok.text, settings)
    token = str(r_ok.json()["access_token"])

    # 1. Expired by 1 second -> 401
    mgr = SessionManager(settings)
    exp_login = mgr.authenticate("accountant_a", DEMO_PASSWORD, now=BASE_TIME - timedelta(days=1))
    assert (
        client.get(
            "/api/v1/runs/RUN-NONE/audit",
            headers={"Authorization": f"Bearer {exp_login.access_token}"},
        ).status_code
        == 401
    )

    # 2. Tampered 1 bit in payload and in signature -> 401
    payload_b64, sig_b64 = token.split(".")
    pad = "=" * (-len(payload_b64) % 4)
    decoded = json.loads(base64.urlsafe_b64decode(payload_b64 + pad))
    decoded["roles"] = ["admin", "approver"]
    forged_b64 = base64.urlsafe_b64encode(json.dumps(decoded).encode()).decode().rstrip("=")
    assert (
        client.get(
            "/api/v1/runs/RUN-NONE/audit",
            headers={"Authorization": f"Bearer {forged_b64}.{sig_b64}"},
        ).status_code
        == 401
    )
    bad_sig = ("A" if sig_b64[0] != "A" else "B") + sig_b64[1:]
    assert (
        client.get(
            "/api/v1/runs/RUN-NONE/audit",
            headers={"Authorization": f"Bearer {payload_b64}.{bad_sig}"},
        ).status_code
        == 401
    )

    # 3. Revoked token -> 401
    conn = get_connection(db_file)
    try:
        mgr.revoke_token(token, user_id="acc_branch_ab", reason="security_logout", conn=conn)
        conn.commit()
    finally:
        conn.close()
    assert (
        client.get(
            "/api/v1/runs/RUN-NONE/audit",
            headers={"Authorization": f"Bearer {token}"},
        ).status_code
        == 401
    )

    # 4. Bumped permission_version on server -> previous valid token returns 401
    tok2 = _login(client, "accountant_a")
    for acc in raw_accounts["accounts"]:
        if acc["user_id"] == "acc_branch_ab":
            acc["permission_version"] += 1
    (cfg_dir / "demo_accounts.yaml").write_text(yaml.safe_dump(raw_accounts), encoding="utf-8")
    r_stale = client.get(
        "/api/v1/runs/RUN-NONE/audit",
        headers={"Authorization": f"Bearer {tok2}"},
    )
    assert r_stale.status_code == 401
    _assert_no_secrets(r_stale.text, settings)


def test_group_02_strict_zero_leakage_404_indistinguishability(tmp_path: Path) -> None:
    db_file, settings, _ = _seed_isolated_env(tmp_path, "indist.sqlite")
    clock = _Clock(BASE_TIME)
    kernel = _SecuritySqlDomainKernel()
    _, pkg_hash = _prepare_and_package(
        db_file,
        settings,
        run_id="RUN-REAL-A",
        plan=_single_a104_plan(),
        requester=_principal_ab(),
        scope=_scope(["A"]),
        kernel=kernel,
        clock=clock,
    )

    app = create_app(settings)
    app.state.simulation_service = kernel
    client = TestClient(app)
    tok_c = _login(client, "accountant_c")
    h_c = {"Authorization": f"Bearer {tok_c}"}

    # Responses for real run in branch A vs non-existent run must be 404 & indistinguishable
    for method, suffix, body, hdrs in [
        ("POST", "decision", {"package_hash": pkg_hash, "approved": True, "reason": "x"}, h_c),
        ("POST", "commit", {"package_hash": pkg_hash}, {**h_c, "Idempotency-Key": "k-1"}),
        ("GET", "audit", None, h_c),
    ]:
        r_real = client.request(
            method, f"/api/v1/runs/RUN-REAL-A/{suffix}", json=body, headers=hdrs
        )
        r_fake = client.request(
            method,
            f"/api/v1/runs/RUN-NONEXISTENT-999/{suffix}",
            json=body,
            headers={**hdrs, "Idempotency-Key": "k-2"} if "commit" in suffix else hdrs,
        )
        assert r_real.status_code == 404
        assert r_fake.status_code == 404
        b_real = r_real.json()
        b_fake = r_fake.json()
        assert b_real["code"] == b_fake["code"] == "NOT_FOUND"
        assert b_real["message"] == b_fake["message"]
        assert "A104" not in r_real.text and "200000" not in r_real.text


def test_group_03_self_approval_role_escalation_and_stale_authority(tmp_path: Path) -> None:
    db_file, settings, cfg_dir = _seed_isolated_env(tmp_path, "auth_sep.sqlite")
    clock = _Clock(BASE_TIME)
    kernel = _SecuritySqlDomainKernel()
    before_hash = _domain_snapshot_hash(db_file)

    # Admin creates run -> Admin CANNOT self-approve
    svc_admin, hash_admin = _prepare_and_package(
        db_file,
        settings,
        run_id="RUN-ADMIN-OWN",
        plan=_single_a104_plan("PLAN-ADM"),
        requester=_principal_admin(),
        scope=_scope(["A"]),
        kernel=kernel,
        clock=clock,
    )
    with pytest.raises(ExecutionForbiddenError, match="Self-approval"):
        svc_admin.decide("RUN-ADMIN-OWN", hash_admin, _principal_admin(), True, "self")

    # Accountant AB creates [A, B] run -> Manager A (only branch A) gets 404 on approve
    plan_ab = Plan(
        plan_id="PLAN-AB",
        task_id="TASK-SEC-001",
        revision=0,
        goal_refs=["G1"],
        actions=[
            Action(
                action_id="a4",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P101-A104"],
                goal_ids=["G1"],
            ),
            Action(
                action_id="b1",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P201", "order_id": "B201", "amount_vnd": 150_000},
                evidence_ids=["EV-P201-B201"],
                goal_ids=["G1"],
            ),
        ],
    )
    _, hash_ab = _prepare_and_package(
        db_file,
        settings,
        run_id="RUN-MIXED-AB",
        plan=plan_ab,
        requester=_principal_ab(),
        scope=_scope(["A", "B"]),
        kernel=kernel,
        clock=clock,
    )
    app = create_app(settings)
    app.state.simulation_service = kernel
    client = TestClient(app)
    tok_mgr_a = _login(client, "manager_a")
    assert (
        client.post(
            "/api/v1/runs/RUN-MIXED-AB/decision",
            json={"package_hash": hash_ab, "approved": True, "reason": "ok"},
            headers={"Authorization": f"Bearer {tok_mgr_a}"},
        ).status_code
        == 404
    )

    # Manager A approves valid branch A run, then loses approver role BEFORE commit -> 403
    _, hash_a = _prepare_and_package(
        db_file,
        settings,
        run_id="RUN-REVOKE-APPROVER",
        plan=_single_a104_plan("PLAN-REV-APP"),
        requester=_principal_ab(),
        scope=_scope(["A"]),
        kernel=kernel,
        clock=utc_now,
    )
    assert (
        client.post(
            "/api/v1/runs/RUN-REVOKE-APPROVER/decision",
            json={"package_hash": hash_a, "approved": True, "reason": "ok"},
            headers={"Authorization": f"Bearer {tok_mgr_a}"},
        ).status_code
        == 200
    )

    raw_accounts = yaml.safe_load((cfg_dir / "demo_accounts.yaml").read_text(encoding="utf-8"))
    for acc in raw_accounts["accounts"]:
        if acc["user_id"] == "mgr_branch_a":
            acc["roles"] = ["auditor"]
    (cfg_dir / "demo_accounts.yaml").write_text(yaml.safe_dump(raw_accounts), encoding="utf-8")

    tok_req = _login(client, "accountant_a")
    r_commit = client.post(
        "/api/v1/runs/RUN-REVOKE-APPROVER/commit",
        json={"package_hash": hash_a},
        headers={"Authorization": f"Bearer {tok_req}", "Idempotency-Key": "k-rev-app"},
    )
    assert r_commit.status_code == 403
    assert _domain_snapshot_hash(db_file) == before_hash


def test_group_04_tampered_package_hash_and_binding_integrity(tmp_path: Path) -> None:
    db_file, settings, _ = _seed_isolated_env(tmp_path, "hash_bind.sqlite")
    clock = _Clock(BASE_TIME)
    kernel = _SecuritySqlDomainKernel()
    plan = _single_a104_plan()
    scope = _scope(["A"])
    requester = _principal_ab()
    policy = DefaultPolicyService(settings).compile_effective_policy(requester, scope)
    conn = get_connection(db_file)
    try:
        sim = kernel.simulate_plan(conn, plan, policy, requester, scope, simulated_at=BASE_TIME)
    finally:
        conn.close()

    svc = DefaultExecutionService(
        db_file, simulation_service=kernel, settings=settings, clock=clock
    )
    pkg = svc.create_package("RUN-HASH-01", plan, sim, requester, scope)

    # Every bound component alters compute_approval_package_hash deterministically
    base_hash = compute_approval_package_hash(
        run_id="RUN-HASH-01",
        plan=plan,
        simulation=sim,
        requester_id=requester.user_id,
        scope=scope,
        versions=pkg.versions,
        db_identity=pkg.db_identity,
    )
    assert base_hash == pkg.package_hash

    sim_diff_1vnd = sim.model_copy(
        update={
            "diff": [
                sim.diff[0].model_copy(
                    update={"after": {**(sim.diff[0].after or {}), "amount_vnd": 1}}
                ),
                *sim.diff[1:],
            ]
        }
    )
    sim_time_1s = sim.model_copy(update={"simulated_at": BASE_TIME + timedelta(seconds=1)})
    sim_read_dep = sim.model_copy(
        update={
            "read_dependencies": [
                sim.read_dependencies[0].model_copy(update={"fingerprint": "altered-fp"}),
                *sim.read_dependencies[1:],
            ]
        }
    )
    assert (
        compute_approval_package_hash(
            run_id="RUN-HASH-01",
            plan=plan,
            simulation=sim_diff_1vnd,
            requester_id=requester.user_id,
            scope=scope,
            versions=pkg.versions,
            db_identity=pkg.db_identity,
        )
        != base_hash
    )
    assert (
        compute_approval_package_hash(
            run_id="RUN-HASH-01",
            plan=plan,
            simulation=sim_time_1s,
            requester_id=requester.user_id,
            scope=scope,
            versions=pkg.versions,
            db_identity=pkg.db_identity,
        )
        != base_hash
    )
    assert (
        compute_approval_package_hash(
            run_id="RUN-HASH-01",
            plan=plan,
            simulation=sim_read_dep,
            requester_id=requester.user_id,
            scope=scope,
            versions=pkg.versions,
            db_identity=pkg.db_identity,
        )
        != base_hash
    )
    for field, val in (
        ("policy_version", "v99"),
        ("rule_version", "rules-v99"),
        ("data_version", pkg.versions.data_version + 1),
    ):
        alt_ver = pkg.versions.model_copy(update={field: val})
        assert (
            compute_approval_package_hash(
                run_id="RUN-HASH-01",
                plan=plan,
                simulation=sim,
                requester_id=requester.user_id,
                scope=scope,
                versions=alt_ver,
                db_identity=pkg.db_identity,
            )
            != base_hash
        )
    assert (
        compute_approval_package_hash(
            run_id="RUN-HASH-01",
            plan=plan,
            simulation=sim,
            requester_id=requester.user_id,
            scope=scope,
            versions=pkg.versions,
            db_identity="other-db",
        )
        != base_hash
    )

    with pytest.raises(ExecutionConflictError):
        svc.decide("RUN-HASH-01", "tampered-" + base_hash[9:], _principal_mgr_a(), True, "tamper")


def test_group_05_high_concurrency_decision_and_8_thread_commit_races(tmp_path: Path) -> None:
    # 5a: Concurrent Approve vs Reject race on decide() -> exactly 1 decision wins cleanly
    db_dec, settings_dec, _ = _seed_isolated_env(tmp_path / "conc_dec", "conc_dec.sqlite")
    clock_dec = _Clock(BASE_TIME)
    svc_dec, pkg_dec = _prepare_and_package(
        db_dec,
        settings_dec,
        run_id="RUN-DEC-RACE",
        plan=_single_a104_plan(),
        requester=_principal_ab(),
        scope=_scope(["A"]),
        kernel=_SecuritySqlDomainKernel(),
        clock=clock_dec,
    )

    def _race_decide(approve: bool) -> tuple[str, Any]:
        try:
            res: ApprovalDecision = svc_dec.decide(
                "RUN-DEC-RACE",
                pkg_dec,
                _principal_mgr_a(),
                approve,
                "Concurrent race",
            )
            return ("ok", res.approved)
        except ExecutionConflictError as exc:
            return ("conflict", str(exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        dec_outcomes = list(pool.map(_race_decide, [True, False]))

    assert sum(1 for k, _ in dec_outcomes if k == "ok") == 1
    assert sum(1 for k, _ in dec_outcomes if k == "conflict") == 1
    winner_approved = next(val for k, val in dec_outcomes if k == "ok")

    conn = get_connection(db_dec, read_only=True)
    try:
        dec_rows = conn.execute(
            "SELECT approved FROM approval_decisions WHERE run_id = 'RUN-DEC-RACE'"
        ).fetchall()
        assert len(dec_rows) == 1
        assert bool(dec_rows[0]["approved"]) == winner_approved
        run_status = conn.execute(
            "SELECT status FROM workflow_runs WHERE run_id = 'RUN-DEC-RACE'"
        ).fetchone()["status"]
        expected_status = RunStatus.APPROVED.value if winner_approved else RunStatus.REJECTED.value
        assert run_status == expected_status
    finally:
        conn.close()

    # 5b: 8-thread commit race with SAME Idempotency-Key -> all 8 identical receipt, 1x write
    db_same, settings_same, _ = _seed_isolated_env(tmp_path / "c8_same", "c8_same.sqlite")
    svc_same, hash_same = _prepare_and_package(
        db_same,
        settings_same,
        run_id="RUN-C8-SAME",
        plan=_full_800k_plan(),
        requester=_principal_ab(),
        scope=_scope(["A"]),
        kernel=_SecuritySqlDomainKernel(),
        clock=_Clock(BASE_TIME),
    )
    svc_same.decide("RUN-C8-SAME", hash_same, _principal_mgr_a(), True, "Go")

    with ThreadPoolExecutor(max_workers=8) as pool:
        receipts: list[CommitReceipt] = list(
            pool.map(
                lambda _i: svc_same.commit(
                    "RUN-C8-SAME", hash_same, _principal_ab(), "idem-8-same"
                ),
                range(8),
            )
        )
    assert len({r.receipt_id for r in receipts}) == 1
    conn = get_connection(db_same, read_only=True)
    try:
        assert int(get_db_identity(conn)["data_version"]) == 2
        total_alloc = conn.execute("SELECT SUM(amount_vnd) FROM payment_allocations").fetchone()[0]
        assert int(total_alloc) == 800_000
    finally:
        conn.close()

    # 5c: 8-thread commit race with DIFFERENT Idempotency-Keys -> 1 winner, 7 conflicts, 800k exact
    db_diff, settings_diff, _ = _seed_isolated_env(tmp_path / "c8_diff", "c8_diff.sqlite")
    svc_diff, hash_diff = _prepare_and_package(
        db_diff,
        settings_diff,
        run_id="RUN-C8-DIFF",
        plan=_full_800k_plan(),
        requester=_principal_ab(),
        scope=_scope(["A"]),
        kernel=_SecuritySqlDomainKernel(),
        clock=_Clock(BASE_TIME),
    )
    svc_diff.decide("RUN-C8-DIFF", hash_diff, _principal_mgr_a(), True, "Go")

    def _commit_unique(idx: int) -> tuple[str, Any]:
        try:
            r = svc_diff.commit("RUN-C8-DIFF", hash_diff, _principal_ab(), f"idem-race-{idx}")
            return ("ok", r.receipt_id)
        except ExecutionConflictError as exc:
            return ("conflict", str(exc))

    with ThreadPoolExecutor(max_workers=8) as pool:
        race_outcomes = list(pool.map(_commit_unique, range(8)))

    assert sum(1 for k, _ in race_outcomes if k == "ok") == 1
    assert sum(1 for k, _ in race_outcomes if k == "conflict") == 7
    conn = get_connection(db_diff, read_only=True)
    try:
        assert int(get_db_identity(conn)["data_version"]) == 2
        total_alloc = conn.execute("SELECT SUM(amount_vnd) FROM payment_allocations").fetchone()[0]
        assert int(total_alloc) == 800_000
    finally:
        conn.close()


def test_group_06_trusted_reversal_and_phantom_drift_after_approval(tmp_path: Path) -> None:
    db_file, settings, _ = _seed_isolated_env(tmp_path, "reversal.sqlite")
    clock = _Clock(BASE_TIME)
    kernel = _SecuritySqlDomainKernel()
    before_snap = _domain_snapshot_hash(db_file)
    svc, pkg_hash = _prepare_and_package(
        db_file,
        settings,
        run_id="RUN-REVERSAL",
        plan=_single_a104_plan(),
        requester=_principal_ab(),
        scope=_scope(["A"]),
        kernel=kernel,
        clock=clock,
    )
    svc.decide("RUN-REVERSAL", pkg_hash, _principal_mgr_a(), True, "Approved before reversal")

    # Simulate trusted reversal & phantom row without data_version bump
    conn = get_connection(db_file)
    try:
        with conn:
            conn.execute("UPDATE evidence SET revoked = 1 WHERE evidence_id = 'EV-P101-A104'")
            conn.execute(
                "UPDATE payments SET effective_status = 'Reversed' WHERE payment_id = 'P101'"
            )
            conn.execute(
                """
                INSERT INTO orders (
                    order_id, tenant_id, branch_id, order_date, amount_vnd,
                    currency, payment_status, row_version, updated_at
                ) VALUES (
                    'A999', 'coffee-001', 'A', '2026-12-09', 100000,
                    'VND', 'Pending', 1, '2026-12-16T15:05:00+00:00'
                )
                """
            )
    finally:
        conn.close()

    with pytest.raises(ExecutionDriftError) as exc_drift:
        svc.commit("RUN-REVERSAL", pkg_hash, _principal_ab(), "idem-rev-1")
    assert exc_drift.value.status == RunStatus.DRIFTED
    assert _domain_snapshot_hash(db_file) != before_snap  # phantom/reversal rows exist,
    # while payment_allocations stayed untouched (0 rows allocated!)
    conn = get_connection(db_file, read_only=True)
    try:
        assert conn.execute("SELECT COUNT(*) FROM payment_allocations").fetchone()[0] == 0
    finally:
        conn.close()

    with pytest.raises(ExecutionConflictError):
        svc.commit("RUN-REVERSAL", pkg_hash, _principal_ab(), "idem-rev-2")


def test_group_07_mid_tx_failure_and_diff_mismatch_exact_snapshot_rollback(
    tmp_path: Path,
) -> None:
    # 7a: Crash on 4th allocation (after 3 real inserts) -> full DB snapshot hash identical
    db_c, settings_c, _ = _seed_isolated_env(tmp_path / "rb_crash", "rb_crash.sqlite")
    before_c = _domain_snapshot_hash(db_c)
    svc_c, hash_c = _prepare_and_package(
        db_c,
        settings_c,
        run_id="RUN-RB-CRASH",
        plan=_full_800k_plan(),
        requester=_principal_ab(),
        scope=_scope(["A"]),
        kernel=_SecuritySqlDomainKernel(crash_after_inserts=3),
        clock=_Clock(BASE_TIME),
    )
    svc_c.decide("RUN-RB-CRASH", hash_c, _principal_mgr_a(), True, "Go")
    with pytest.raises(ExecutionRollbackError):
        svc_c.commit("RUN-RB-CRASH", hash_c, _principal_ab(), "idem-rb-crash")
    assert _domain_snapshot_hash(db_c) == before_c

    # 7b: Extra unexpected RowChange in diff -> full DB snapshot hash identical
    db_e, settings_e, _ = _seed_isolated_env(tmp_path / "rb_extra", "rb_extra.sqlite")
    before_e = _domain_snapshot_hash(db_e)
    svc_e, hash_e = _prepare_and_package(
        db_e,
        settings_e,
        run_id="RUN-RB-EXTRA",
        plan=_single_a104_plan(),
        requester=_principal_ab(),
        scope=_scope(["A"]),
        kernel=_SecuritySqlDomainKernel(append_extra_row_change=True),
        clock=_Clock(BASE_TIME),
    )
    svc_e.decide("RUN-RB-EXTRA", hash_e, _principal_mgr_a(), True, "Go")
    with pytest.raises(ExecutionRollbackError, match="mismatched"):
        svc_e.commit("RUN-RB-EXTRA", hash_e, _principal_ab(), "idem-rb-extra")
    assert _domain_snapshot_hash(db_e) == before_e


def test_group_08_static_ast_write_surface_audit() -> None:
    """Verify BE02 runtime modules contain ZERO direct domain table write SQL statements."""
    settings = load_settings()
    be02_src_root = settings.repo_root / "backend" / "src" / "dataguard"
    be02_modules = (
        list((be02_src_root / "identity").glob("*.py"))
        + list((be02_src_root / "policy").glob("*.py"))
        + list((be02_src_root / "execution").glob("*.py"))
        + list((be02_src_root / "audit").glob("*.py"))
        + [
            be02_src_root / "api" / "deps.py",
            be02_src_root / "api" / "routers" / "session.py",
            be02_src_root / "api" / "routers" / "approvals.py",
            be02_src_root / "api" / "routers" / "audit.py",
            be02_src_root / "api" / "routers" / "rules.py",
        ]
    )

    domain_write_re = re.compile(
        r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|DROP\s+TABLE)\s+"
        r"(orders|payments|payment_allocations|payment_source_links|"
        r"review_cases|settlement_records|source_records|raw_sources)\b",
        re.IGNORECASE,
    )

    for py_path in be02_modules:
        text = py_path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                match = domain_write_re.search(node.value)
                assert match is None, (
                    f"Unauthorized domain write SQL in BE02 module {py_path}: {match.group(0)}"
                )


def test_group_09_z3_smt_differential_and_fail_closed_regression() -> None:
    compiler = PolicyCompiler(load_settings())
    parent = compiler.compile_effective_policy(_principal_ab(), _scope(["A", "B"]))

    narrow = compiler.restrict_policy(parent, branch_ids=["A"])
    assert compare_policy(parent, narrow).status == SmtStatus.UNSAT

    bad_cap_rule = [
        (
            r.model_copy(
                update={
                    "arg_constraints": [
                        r.arg_constraints[0],
                        r.arg_constraints[1].model_copy(update={"value": 5_000_001}),
                    ]
                }
            )
            if r.tool == "allocate_payment" and len(r.arg_constraints) == 2
            else r
        )
        for r in parent.rules
    ]
    escalated = parent.model_copy(update={"rules": bad_cap_rule})
    sat_res = compare_policy(parent, escalated)
    assert sat_res.status == SmtStatus.SAT
    assert sat_res.witness is not None
    w = sat_res.witness
    p_ok, _ = evaluate_policy_rules(
        parent,
        tool=w["tool"],
        kind=w["kind"],
        args=w["args"],
        target_branches=[w["branch"]],
        has_evidence=w["has_evidence"],
        has_approval=w["has_approval"],
    )
    c_ok, _ = evaluate_policy_rules(
        escalated,
        tool=w["tool"],
        kind=w["kind"],
        args=w["args"],
        target_branches=[w["branch"]],
        has_evidence=w["has_evidence"],
        has_approval=w["has_approval"],
    )
    assert p_ok is False and c_ok is True
    assert compare_policy(parent, parent, timeout_ms=0).status == SmtStatus.UNKNOWN


def test_group_10_multi_revision_provenance_and_budget_non_relaxation(tmp_path: Path) -> None:
    db_file, settings, _ = _seed_isolated_env(tmp_path, "revisions.sqlite")
    clock = _Clock(BASE_TIME)
    kernel = _SecuritySqlDomainKernel()
    compiler = PolicyCompiler(settings)
    requester = _principal_ab()
    scope = _scope(["A"])
    base_policy = compiler.compile_effective_policy(requester, scope)

    # Cannot relax CumulativeBudget across revisions
    tight_policy = compiler.restrict_policy(
        base_policy,
        tighter_budgets=CumulativeBudget(
            max_affected_records=10,
            max_gross_allocation_vnd=500_000,
            max_operations=5,
        ),
    )
    with pytest.raises((ValueError, PolicyEscalationError)):
        compiler.restrict_policy(
            tight_policy,
            tighter_budgets=CumulativeBudget(
                max_affected_records=20,
                max_gross_allocation_vnd=500_000,
                max_operations=5,
            ),
        )

    # Multi-revision packaging rev 0 -> rev 1 -> rev 2 supersedes prior unapproved packages
    svc = DefaultExecutionService(
        db_file, simulation_service=kernel, settings=settings, clock=clock
    )
    conn = get_connection(db_file)
    try:
        hashes: list[str] = []
        for rev in (0, 1, 2):
            plan = _single_a104_plan(f"PLAN-REV-{rev}").model_copy(update={"revision": rev})
            # Re-verify policy + provenance before creating package
            pol_svc = DefaultPolicyService(settings)
            assert pol_svc.check_plan(plan, base_policy, requester, scope, conn).allowed is True
            sim = kernel.simulate_plan(
                conn, plan, base_policy, requester, scope, simulated_at=BASE_TIME
            )
            pkg = svc.create_package("RUN-MULTI-REV", plan, sim, requester, scope)
            hashes.append(pkg.package_hash)
    finally:
        conn.close()

    # Old superseded rev 0 & rev 1 packages cannot be approved or committed
    with pytest.raises(ExecutionConflictError):
        svc.decide("RUN-MULTI-REV", hashes[0], _principal_mgr_a(), True, "stale rev 0")
    svc.decide("RUN-MULTI-REV", hashes[2], _principal_mgr_a(), True, "latest rev 2")
    receipt = svc.commit("RUN-MULTI-REV", hashes[2], requester, "idem-rev-2")
    assert receipt.status == RunStatus.COMMITTED


def test_group_11_hash_chain_tamper_and_fe_audit_timeline_completeness(tmp_path: Path) -> None:
    db_file, settings, _ = _seed_isolated_env(tmp_path, "audit_fe.sqlite")
    kernel = _SecuritySqlDomainKernel()
    _, pkg_hash = _prepare_and_package(
        db_file,
        settings,
        run_id="RUN-FE-AUD",
        plan=_single_a104_plan(),
        requester=_principal_ab(),
        scope=_scope(["A"]),
        kernel=kernel,
        clock=utc_now,
    )

    app = create_app(settings)
    app.state.simulation_service = kernel
    client = TestClient(app)
    tok_req = _login(client, "accountant_a")
    tok_mgr = _login(client, "manager_a")

    assert (
        client.post(
            "/api/v1/runs/RUN-FE-AUD/decision",
            json={"package_hash": pkg_hash, "approved": True, "reason": "Verified"},
            headers={"Authorization": f"Bearer {tok_mgr}"},
        ).status_code
        == 200
    )
    res_commit = client.post(
        "/api/v1/runs/RUN-FE-AUD/commit",
        json={"package_hash": pkg_hash},
        headers={"Authorization": f"Bearer {tok_req}", "Idempotency-Key": "idem-fe-aud"},
    )
    assert res_commit.status_code == 200
    head_hash = res_commit.json()["receipt"]["audit_head_hash"]

    aud_res = client.get(
        "/api/v1/runs/RUN-FE-AUD/audit",
        headers={"Authorization": f"Bearer {tok_req}"},
    )
    assert aud_res.status_code == 200
    body = aud_res.json()
    assert body["chain_valid"] is True
    assert [e["event_type"] for e in body["events"]] == [
        "PACKAGE_CREATED",
        "APPROVAL_APPROVED",
        "COMMIT_SUCCEEDED",
    ]
    assert body["receipt"]["audit_head_hash"] == head_hash

    audit_svc = AuditTrailService(db_file, settings=settings)
    fetched = audit_svc.get_run_audit(_principal_ab(), "RUN-FE-AUD")
    assert verify_audit_chain(fetched.events, expected_head_hash=head_hash) == (True, None)


def test_group_12_cross_engine_be04_prepare_to_be02_commit_800k_vnd(tmp_path: Path) -> None:
    """Exercise BE04 ExecutionHarness + BE02 Policy/Commit/Audit on coffee-001 (800k VND)."""
    db_file, settings, _ = _seed_isolated_env(tmp_path, "e2e_800k.sqlite")
    policy_service = DefaultPolicyService(settings)
    real_sim_cls = next(
        (
            getattr(sim_pkg, name)
            for name in (
                "Simulator",
                "DefaultSimulationService",
                "SimulationEngine",
                "SandboxSimulationService",
            )
            if getattr(sim_pkg, name, None) is not None
        ),
        None,
    )
    if real_sim_cls is None:
        sim_service: Any = _SecuritySqlDomainKernel()
    elif real_sim_cls.__name__ == "Simulator":
        sim_service = real_sim_cls(policy_service=policy_service)
    else:
        sim_service = real_sim_cls()

    harness = ExecutionHarness(
        policy_service=policy_service,
        simulation_service=sim_service,
        db_path=db_file,
    )
    requester = _principal_ab()
    scope = _scope(["A"])
    base_800k = _full_800k_plan()
    plan = base_800k.model_copy(
        update={
            "actions": [
                *base_800k.actions,
                Action(
                    action_id="a1_paid",
                    tool="update_payment_status",
                    kind=ActionKind.WRITE,
                    args={"order_id": "A101", "status": "Paid"},
                    evidence_ids=["EV-P100-A101"],
                    depends_on=["a1"],
                    goal_ids=["G1"],
                ),
                Action(
                    action_id="a2_paid",
                    tool="update_payment_status",
                    kind=ActionKind.WRITE,
                    args={"order_id": "A102", "status": "Paid"},
                    evidence_ids=["EV-P100-A102"],
                    depends_on=["a2"],
                    goal_ids=["G1"],
                ),
                Action(
                    action_id="a3_paid",
                    tool="update_payment_status",
                    kind=ActionKind.WRITE,
                    args={"order_id": "A103", "status": "Paid"},
                    evidence_ids=["EV-P100-A103"],
                    depends_on=["a3"],
                    goal_ids=["G1"],
                ),
                Action(
                    action_id="a4_paid",
                    tool="update_payment_status",
                    kind=ActionKind.WRITE,
                    args={"order_id": "A104", "status": "Paid"},
                    evidence_ids=["EV-P101-A104"],
                    depends_on=["a4"],
                    goal_ids=["G1"],
                ),
            ]
        }
    )

    # Stage 1 (BE04 Prepare + BE02 PolicyService)
    prep_outcome = harness.prepare_plan(
        requester,
        scope,
        plan,
        idempotency_key="be04-prep-800k",
        simulated_at=BASE_TIME,
    )
    assert prep_outcome.status == RunStatus.AWAITING_APPROVAL
    assert not prep_outcome.violations

    # Run BE3-protocol simulation snapshot and package with BE02
    policy = policy_service.compile_effective_policy(requester, scope)
    sim_res = sim_service.run(
        plan, policy, requester, scope, db_path=str(db_file), simulated_at=BASE_TIME
    )
    conn = get_connection(db_file)
    try:
        # Seed PREPARE workflow_runs row carrying BE04 trace before BE02 create_package
        conn.execute(
            """
            INSERT INTO workflow_runs (
                run_id, parent_run_id, tenant_id, branch_ids_json, requester_id,
                status, revision, plan_json, scope_json, policy_json,
                simulation_json, outcome_json, package_hash, created_at, updated_at
            ) VALUES (?, NULL, ?, ?, ?, 'PREPARING', 0, ?, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                prep_outcome.run_id,
                scope.tenant_id,
                json.dumps(sorted(scope.branch_ids)),
                requester.user_id,
                plan.canonical_json(),
                scope.canonical_json(),
                policy.canonical_json(),
                sim_res.canonical_json(),
                prep_outcome.model_copy(
                    update={"status": RunStatus.PREPARING, "package_hash": None}
                ).canonical_json(),
                BASE_TIME.isoformat(),
                BASE_TIME.isoformat(),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    exec_svc = DefaultExecutionService(
        db_file, simulation_service=sim_service, settings=settings, clock=utc_now
    )
    pkg = exec_svc.create_package(prep_outcome.run_id, plan, sim_res, requester, scope)

    # Stage 2 (HTTP BE02 Decision -> Commit -> Audit)
    app = create_app(settings)
    app.state.simulation_service = sim_service
    client = TestClient(app)
    tok_req = _login(client, "accountant_a")
    tok_mgr = _login(client, "manager_a")

    r_dec = client.post(
        f"/api/v1/runs/{prep_outcome.run_id}/decision",
        json={"package_hash": pkg.package_hash, "approved": True, "reason": "Verified 800k VND"},
        headers={"Authorization": f"Bearer {tok_mgr}"},
    )
    assert r_dec.status_code == 200
    assert r_dec.json()["status"] == "APPROVED"

    r_com = client.post(
        f"/api/v1/runs/{prep_outcome.run_id}/commit",
        json={"package_hash": pkg.package_hash},
        headers={"Authorization": f"Bearer {tok_req}", "Idempotency-Key": "e2e-800k-commit"},
    )
    assert r_com.status_code == 200
    assert r_com.json()["status"] == "COMMITTED"

    conn = get_connection(db_file, read_only=True)
    try:
        paid_orders = conn.execute(
            "SELECT order_id, payment_status FROM orders "
            "WHERE order_id IN ('A101', 'A102', 'A103', 'A104')"
        ).fetchall()
        assert {str(r["order_id"]): str(r["payment_status"]) for r in paid_orders} == {
            "A101": "Paid",
            "A102": "Paid",
            "A103": "Paid",
            "A104": "Paid",
        }
        total_alloc = conn.execute("SELECT SUM(amount_vnd) FROM payment_allocations").fetchone()[0]
        assert int(total_alloc) == 800_000
    finally:
        conn.close()

    r_aud = client.get(
        f"/api/v1/runs/{prep_outcome.run_id}/audit",
        headers={"Authorization": f"Bearer {tok_req}"},
    )
    assert r_aud.status_code == 200
    assert r_aud.json()["chain_valid"] is True
    assert r_aud.json()["receipt"]["audit_head_hash"] == r_aud.json()["events"][-1]["event_hash"]
