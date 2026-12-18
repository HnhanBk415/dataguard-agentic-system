"""Tests for SHA-256 hash-chain audit trail, verifier, and S2 decision/commit/audit APIs."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from dataguard.api.app import create_app
from dataguard.audit import (
    AuditTrailService,
    compute_trace_event_hash,
    sanitize_audit_payload,
    verify_audit_chain,
)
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
    RunOutcome,
    RunStatus,
    SimulationResult,
    TaskGoal,
    TaskScope,
    utc_now,
)
from dataguard.core.policy_model import EffectivePolicy
from dataguard.core.settings import AppSettings, load_settings
from dataguard.db.connection import get_connection, get_db_identity
from dataguard.db.seed import seed_demo_database
from dataguard.execution import (
    ApprovalManager,
    compute_read_dependency_fingerprint,
)
from dataguard.harness.store import make_trace_event
from dataguard.policy import DefaultPolicyService

DEMO_PASSWORD = "dataguard-demo-2026"
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
SIM_TIME = datetime(2026, 12, 16, 14, 0, 0, tzinfo=UTC)


class _ApiTestSqlKernel:
    """Test-only SimulationService for HTTP S2 approval -> commit -> audit verification."""

    def __init__(self, *, crash_after_inserts: int | None = None) -> None:
        self.crash_after_inserts = crash_after_inserts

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
        stub = ReadDependency(
            table="orders",
            predicate_key="branch_id=A",
            record_ids=[],
            row_count=0,
            fingerprint="x",
        )
        cnt, ids, fp = compute_read_dependency_fingerprint(conn, stub)
        dep = ReadDependency(
            table="orders",
            predicate_key="branch_id=A",
            record_ids=ids,
            row_count=cnt,
            fingerprint=fp,
        )
        identity = get_db_identity(conn)
        conn.execute("SAVEPOINT sp_api_sim")
        try:
            diff = self._apply(conn, plan=plan, scope=scope, ts=simulated_at, crash_after=None)
        finally:
            conn.execute("ROLLBACK TO SAVEPOINT sp_api_sim")
            conn.execute("RELEASE SAVEPOINT sp_api_sim")

        return SimulationResult(
            verified=True,
            plan_id=plan.plan_id,
            revision=plan.revision,
            diff_type=DiffType.PREDICTED,
            diff=diff,
            read_dependencies=[dep],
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
        identity = get_db_identity(conn)
        diff = self._apply(
            conn,
            plan=plan,
            scope=scope,
            ts=simulated_at,
            crash_after=self.crash_after_inserts,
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
    def _apply(
        conn: sqlite3.Connection,
        *,
        plan: Plan,
        scope: TaskScope,
        ts: datetime,
        crash_after: int | None,
    ) -> list[RowChange]:
        changes: list[RowChange] = []
        inserts = 0
        for action in plan.topological_order():
            if action.kind != ActionKind.WRITE:
                continue
            if crash_after is not None and inserts >= crash_after:
                raise RuntimeError(f"Injected kernel crash after {inserts} inserts.")

            payment_id = str(action.args["payment_id"])
            order_id = str(action.args["order_id"])
            amount_vnd = int(action.args["amount_vnd"])
            alloc_id = f"ALLOC-{plan.plan_id}-{action.action_id}"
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
                    payment_id,
                    order_id,
                    amount_vnd,
                    ev_id,
                    f"{plan.plan_id}:{action.action_id}",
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


def _scope_a() -> TaskScope:
    return TaskScope(
        task_id="TASK-API-001",
        tenant_id="coffee-001",
        branch_ids=["A"],
        date_start=datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ),
        date_end_exclusive=datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
        goals=[TaskGoal(goal_id="G1", description="Allocate verified orders")],
    )


def _plan_a(plan_id: str = "PLAN-API-A") -> Plan:
    return Plan(
        plan_id=plan_id,
        task_id="TASK-API-001",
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
        ],
    )


def _seed_db(tmp_path: Path, name: str = "s2_api.sqlite") -> tuple[Path, AppSettings]:
    base = load_settings()
    db_file = tmp_path / name
    seed_demo_database(
        db_file,
        base.resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    return db_file, load_settings(db_path=db_file)


def _login(client: TestClient, username: str) -> str:
    res = client.post("/api/v1/session", json={"username": username, "password": DEMO_PASSWORD})
    assert res.status_code == 200, res.text
    return str(res.json()["access_token"])


def _seed_prepared_run(
    db_file: Path,
    settings: AppSettings,
    *,
    run_id: str,
    kernel: _ApiTestSqlKernel,
    include_prepare_trace: bool = False,
) -> str:
    requester = _principal_ab()
    scope = _scope_a()
    plan = _plan_a(plan_id=f"PLAN-{run_id}")
    policy = DefaultPolicyService(settings).compile_effective_policy(requester, scope)

    conn = get_connection(db_file)
    try:
        sim = kernel.simulate_plan(conn, plan, policy, requester, scope, simulated_at=SIM_TIME)
        if include_prepare_trace:
            ev1 = make_trace_event(
                run_id=run_id,
                seq=1,
                stage="PREPARE",
                event_type="PLAN_DRAFTED",
                actor_id=requester.user_id,
                payload={"plan_id": plan.plan_id, "step": 1},
                prev_hash=None,
                timestamp=SIM_TIME,
            )
            ev2 = make_trace_event(
                run_id=run_id,
                seq=2,
                stage="PREPARE",
                event_type="SIMULATION_VERIFIED",
                actor_id="system",
                payload={"diff_count": len(sim.diff)},
                prev_hash=ev1.event_hash,
                timestamp=SIM_TIME,
            )
            preparing_outcome = RunOutcome(
                run_id=run_id,
                status=RunStatus.PREPARING,
                revision=0,
                plan=plan,
                trace=[ev1, ev2],
            )
            conn.execute(
                """
                INSERT INTO workflow_runs (
                    run_id, parent_run_id, tenant_id, branch_ids_json, requester_id,
                    status, revision, plan_json, scope_json, policy_json,
                    simulation_json, outcome_json, package_hash, created_at, updated_at
                ) VALUES (?, NULL, ?, ?, ?, 'PREPARING', 0, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    run_id,
                    scope.tenant_id,
                    json.dumps(sorted(scope.branch_ids)),
                    requester.user_id,
                    plan.canonical_json(),
                    scope.canonical_json(),
                    policy.canonical_json(),
                    sim.canonical_json(),
                    preparing_outcome.canonical_json(),
                    SIM_TIME.isoformat(),
                    SIM_TIME.isoformat(),
                ),
            )
            conn.commit()
    finally:
        conn.close()

    mgr = ApprovalManager(db_path=db_file, settings=settings, clock=utc_now)
    pkg = mgr.create_package(run_id, plan, sim, requester, scope)
    return pkg.package_hash


def test_audit_chain_compatibility_tamper_detection_sanitization_and_triggers(
    tmp_path: Path,
) -> None:
    db_file, settings = _seed_db(tmp_path, "chain.sqlite")
    audit = AuditTrailService(db_file, settings=settings)

    # Verify sanitize_audit_payload strips sensitive keys cleanly
    sanitized = sanitize_audit_payload(
        {
            "package_hash": "abc",
            "password": "leak",
            "nested": {"api_key": "k", "session_secret": "s", "access_token": "t", "ok": 42},
        }
    )
    assert sanitized == {"package_hash": "abc", "nested": {"ok": 42}}

    # Verify make_trace_event (BE4) + AuditTrailService.append_event (BE2) form 1 valid chain
    ev1 = make_trace_event(
        run_id="RUN-CHAIN",
        seq=1,
        stage="PREPARE",
        event_type="PLAN_READY",
        actor_id="acc_branch_ab",
        payload={"amount": 250_000},
        prev_hash=None,
        timestamp=SIM_TIME,
    )
    ev2 = make_trace_event(
        run_id="RUN-CHAIN",
        seq=2,
        stage="PREPARE",
        event_type="SIM_OK",
        actor_id="system",
        payload={"verified": True},
        prev_hash=ev1.event_hash,
        timestamp=SIM_TIME,
    )
    assert ev1.event_hash == compute_trace_event_hash(
        run_id="RUN-CHAIN",
        seq=1,
        stage="PREPARE",
        event_type="PLAN_READY",
        actor_id="acc_branch_ab",
        timestamp=SIM_TIME,
        payload={"amount": 250_000},
        prev_hash=None,
    )

    conn = get_connection(db_file)
    try:
        conn.execute(
            """
            INSERT INTO workflow_runs (
                run_id, parent_run_id, tenant_id, branch_ids_json, requester_id,
                status, revision, outcome_json, created_at, updated_at
            ) VALUES ('RUN-CHAIN', NULL, 'coffee-001', '["A"]', 'acc_branch_ab',
                      'PREPARING', 0, '{"run_id":"RUN-CHAIN","status":"PREPARING"}', ?, ?)
            """,
            (SIM_TIME.isoformat(), SIM_TIME.isoformat()),
        )
        ingested = audit.ingest_prepare_trace(
            conn,
            run_id="RUN-CHAIN",
            tenant_id="coffee-001",
            branch_ids=["A"],
            events=[ev1, ev2],
        )
        assert len(ingested) == 2

        ev3 = audit.append_event(
            conn,
            run_id="RUN-CHAIN",
            tenant_id="coffee-001",
            branch_ids=["A"],
            stage="COMMIT",
            event_type="COMMIT_SUCCEEDED",
            actor_id="acc_branch_ab",
            payload={"password": "must-be-stripped", "receipt_id": "RCP-1"},
            timestamp=SIM_TIME,
        )
        assert ev3.seq == 3
        assert ev3.prev_hash == ev2.event_hash
        assert "password" not in ev3.payload
        conn.commit()

        # Immutability triggers reject UPDATE and DELETE directly on audit_events
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute("UPDATE audit_events SET stage = 'TAMPERED' WHERE seq = 1")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute("DELETE FROM audit_events WHERE seq = 3")
    finally:
        conn.close()

    full = [ev1, ev2, ev3]
    assert verify_audit_chain(full, expected_head_hash=ev3.event_hash) == (True, None)

    # 1-char payload tamper fails verification
    bad_payload = full[1].model_copy(update={"payload": {"verified": False}})
    ok, reason = verify_audit_chain([ev1, bad_payload, ev3])
    assert ok is False and "Tampered event_hash" in (reason or "")

    # 1-char event_hash tamper fails verification
    assert ev2.event_hash is not None
    flipped_char = "0" if ev2.event_hash[0] != "0" else "1"
    bad_hash = full[1].model_copy(update={"event_hash": flipped_char + ev2.event_hash[1:]})
    ok, reason = verify_audit_chain([ev1, bad_hash, ev3])
    assert ok is False and "Tampered event_hash" in (reason or "")

    # Broken prev_hash link fails verification
    bad_prev = ev3.model_copy(update={"prev_hash": "deadbeef"})
    ok, reason = verify_audit_chain([ev1, ev2, bad_prev])
    assert ok is False and "Broken prev_hash" in (reason or "")

    # Missing seq gap fails verification
    ok, reason = verify_audit_chain([ev1, ev3])
    assert ok is False and "Expected sequence 2" in (reason or "")

    # Unanchored head hash fails verification
    ok, reason = verify_audit_chain(full, expected_head_hash="not-in-chain")
    assert ok is False and "audit_head_hash" in (reason or "")


def test_end_to_end_http_decision_commit_audit_rbac_and_restart(tmp_path: Path) -> None:
    db_file, settings = _seed_db(tmp_path, "e2e_s2.sqlite")
    kernel = _ApiTestSqlKernel()
    pkg_hash = _seed_prepared_run(
        db_file, settings, run_id="RUN-HTTP-01", kernel=kernel, include_prepare_trace=True
    )

    app = create_app(settings)
    app.state.simulation_service = kernel
    client = TestClient(app)

    # Missing Bearer token on all 3 endpoints -> 401
    assert client.post(
        "/api/v1/runs/RUN-HTTP-01/decision",
        json={"package_hash": pkg_hash, "approved": True, "reason": "ok"},
    ).status_code == 401
    assert client.post(
        "/api/v1/runs/RUN-HTTP-01/commit",
        json={"package_hash": pkg_hash},
        headers={"Idempotency-Key": "k-noauth"},
    ).status_code == 401
    assert client.get("/api/v1/runs/RUN-HTTP-01/audit").status_code == 401

    tok_acc_a = _login(client, "accountant_a")
    tok_mgr_a = _login(client, "manager_a")
    tok_acc_c = _login(client, "accountant_c")
    h_acc_a = {"Authorization": f"Bearer {tok_acc_a}"}
    h_mgr_a = {"Authorization": f"Bearer {tok_mgr_a}"}
    h_acc_c = {"Authorization": f"Bearer {tok_acc_c}"}

    # Branch C user receives 404 non-leakage on decision, commit, and audit
    assert client.post(
        "/api/v1/runs/RUN-HTTP-01/decision",
        json={"package_hash": pkg_hash, "approved": True, "reason": "ok"},
        headers=h_acc_c,
    ).status_code == 404
    assert client.post(
        "/api/v1/runs/RUN-HTTP-01/commit",
        json={"package_hash": pkg_hash},
        headers={**h_acc_c, "Idempotency-Key": "k-c-scope"},
    ).status_code == 404
    assert client.get("/api/v1/runs/RUN-HTTP-01/audit", headers=h_acc_c).status_code == 404

    # Self-approval / non-approver role -> 403
    self_dec = client.post(
        "/api/v1/runs/RUN-HTTP-01/decision",
        json={"package_hash": pkg_hash, "approved": True, "reason": "self"},
        headers=h_acc_a,
    )
    assert self_dec.status_code == 403

    # Separate approver manager_a approves -> 200 APPROVED (domain tables unchanged)
    ok_dec = client.post(
        "/api/v1/runs/RUN-HTTP-01/decision",
        json={"package_hash": pkg_hash, "approved": True, "reason": "Verified diff"},
        headers=h_mgr_a,
    )
    assert ok_dec.status_code == 200, ok_dec.text
    dec_body = ok_dec.json()
    assert dec_body["status"] == "APPROVED"
    assert dec_body["approved"] is True
    assert dec_body["approver_id"] == "mgr_branch_a"

    # Missing Idempotency-Key -> 422 VALIDATION_ERROR
    no_idem = client.post(
        "/api/v1/runs/RUN-HTTP-01/commit",
        json={"package_hash": pkg_hash},
        headers=h_acc_a,
    )
    assert no_idem.status_code == 422
    assert no_idem.json()["code"] == "VALIDATION_ERROR"

    # Commit with Idempotency-Key -> 200 COMMITTED + CommitReceipt
    c1 = client.post(
        "/api/v1/runs/RUN-HTTP-01/commit",
        json={"package_hash": pkg_hash},
        headers={**h_acc_a, "Idempotency-Key": "idem-http-01"},
    )
    assert c1.status_code == 200, c1.text
    c1_body = c1.json()
    assert c1_body["status"] == "COMMITTED"
    assert c1_body["drift_detected"] is False
    assert c1_body["rolled_back"] is False
    receipt_1 = c1_body["receipt"]
    assert receipt_1 is not None
    assert receipt_1["data_version_after"] == 2

    # Repeat commit with same Idempotency-Key -> exact same receipt
    c2 = client.post(
        "/api/v1/runs/RUN-HTTP-01/commit",
        json={"package_hash": pkg_hash},
        headers={**h_acc_a, "Idempotency-Key": "idem-http-01"},
    )
    assert c2.status_code == 200
    assert c2.json()["receipt"] == receipt_1

    # Audit endpoint -> valid hash-chain covering PREPARE + PACKAGE + APPROVAL + COMMIT
    aud = client.get("/api/v1/runs/RUN-HTTP-01/audit", headers=h_acc_a)
    assert aud.status_code == 200, aud.text
    aud_body = aud.json()
    assert aud_body["chain_valid"] is True
    assert [ev["event_type"] for ev in aud_body["events"]] == [
        "PLAN_DRAFTED",
        "SIMULATION_VERIFIED",
        "PACKAGE_CREATED",
        "APPROVAL_APPROVED",
        "COMMIT_SUCCEEDED",
    ]
    assert aud_body["receipt"]["audit_head_hash"] == aud_body["events"][-1]["event_hash"]

    # Simulate server restart: brand new FastAPI create_app + TestClient over same SQLite DB
    restarted_app = create_app(settings)
    restarted_app.state.simulation_service = kernel
    restarted_client = TestClient(restarted_app)
    tok_after_restart = _login(restarted_client, "accountant_a")
    h_restarted = {"Authorization": f"Bearer {tok_after_restart}"}

    aud_restarted = restarted_client.get("/api/v1/runs/RUN-HTTP-01/audit", headers=h_restarted)
    assert aud_restarted.status_code == 200
    assert aud_restarted.json()["chain_valid"] is True
    assert aud_restarted.json()["receipt"] == receipt_1

    idem_restarted = restarted_client.post(
        "/api/v1/runs/RUN-HTTP-01/commit",
        json={"package_hash": pkg_hash},
        headers={**h_restarted, "Idempotency-Key": "idem-http-01"},
    )
    assert idem_restarted.status_code == 200
    assert idem_restarted.json()["receipt"] == receipt_1


def test_http_drift_and_rollback_responses_and_501_when_be3_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. HTTP Drift response (status=DRIFTED, drift_detected=True) -> replay returns 409
    db_drift, settings_drift = _seed_db(tmp_path / "drift", "drift_http.sqlite")
    kernel_drift = _ApiTestSqlKernel()
    hash_drift = _seed_prepared_run(
        db_drift, settings_drift, run_id="RUN-HTTP-DRIFT", kernel=kernel_drift
    )
    app_drift = create_app(settings_drift)
    app_drift.state.simulation_service = kernel_drift
    c_drift = TestClient(app_drift)
    tok_acc = _login(c_drift, "accountant_a")
    tok_mgr = _login(c_drift, "manager_a")

    assert c_drift.post(
        "/api/v1/runs/RUN-HTTP-DRIFT/decision",
        json={"package_hash": hash_drift, "approved": True, "reason": "ok"},
        headers={"Authorization": f"Bearer {tok_mgr}"},
    ).status_code == 200

    conn = get_connection(db_drift)
    try:
        conn.execute("UPDATE system_state SET data_version = 99 WHERE id = 1")
        conn.commit()
    finally:
        conn.close()

    res_drift = c_drift.post(
        "/api/v1/runs/RUN-HTTP-DRIFT/commit",
        json={"package_hash": hash_drift},
        headers={"Authorization": f"Bearer {tok_acc}", "Idempotency-Key": "idem-d1"},
    )
    assert res_drift.status_code == 200, res_drift.text
    d_body = res_drift.json()
    assert d_body["status"] == "DRIFTED"
    assert d_body["drift_detected"] is True
    assert d_body["rolled_back"] is False
    assert d_body["receipt"] is None

    # Subsequent retry on invalidated drifted run -> 409 CONFLICT
    assert c_drift.post(
        "/api/v1/runs/RUN-HTTP-DRIFT/commit",
        json={"package_hash": hash_drift},
        headers={"Authorization": f"Bearer {tok_acc}", "Idempotency-Key": "idem-d2"},
    ).status_code == 409

    aud_d = c_drift.get(
        "/api/v1/runs/RUN-HTTP-DRIFT/audit",
        headers={"Authorization": f"Bearer {tok_acc}"},
    )
    assert aud_d.status_code == 200
    assert aud_d.json()["chain_valid"] is True
    assert aud_d.json()["events"][-1]["event_type"] == "COMMIT_ABORTED_DRIFT"

    # 2. HTTP Rollback response (status=ROLLED_BACK, rolled_back=True) -> replay returns 409
    db_rb, settings_rb = _seed_db(tmp_path / "rb", "rb_http.sqlite")
    crashing_kernel = _ApiTestSqlKernel(crash_after_inserts=1)
    hash_rb = _seed_prepared_run(db_rb, settings_rb, run_id="RUN-HTTP-RB", kernel=crashing_kernel)
    app_rb = create_app(settings_rb)
    app_rb.state.simulation_service = crashing_kernel
    c_rb = TestClient(app_rb)
    tok_acc_rb = _login(c_rb, "accountant_a")
    tok_mgr_rb = _login(c_rb, "manager_a")

    assert c_rb.post(
        "/api/v1/runs/RUN-HTTP-RB/decision",
        json={"package_hash": hash_rb, "approved": True, "reason": "ok"},
        headers={"Authorization": f"Bearer {tok_mgr_rb}"},
    ).status_code == 200

    res_rb = c_rb.post(
        "/api/v1/runs/RUN-HTTP-RB/commit",
        json={"package_hash": hash_rb},
        headers={"Authorization": f"Bearer {tok_acc_rb}", "Idempotency-Key": "idem-rb1"},
    )
    assert res_rb.status_code == 200, res_rb.text
    rb_body = res_rb.json()
    assert rb_body["status"] == "ROLLED_BACK"
    assert rb_body["rolled_back"] is True
    assert rb_body["drift_detected"] is False
    assert rb_body["receipt"] is None

    assert c_rb.post(
        "/api/v1/runs/RUN-HTTP-RB/commit",
        json={"package_hash": hash_rb},
        headers={"Authorization": f"Bearer {tok_acc_rb}", "Idempotency-Key": "idem-rb2"},
    ).status_code == 409

    # 3. Missing BE3 SimulationService on app -> canonical 501 NOT_IMPLEMENTED
    import dataguard.simulation as sim_pkg

    monkeypatch.setattr(sim_pkg, "Simulator", None)
    db_501, settings_501 = _seed_db(tmp_path / "p501", "no_be3.sqlite")
    hash_501 = _seed_prepared_run(
        db_501, settings_501, run_id="RUN-HTTP-501", kernel=_ApiTestSqlKernel()
    )
    app_no_be3 = create_app(settings_501)
    c_501 = TestClient(app_no_be3)
    tok_acc_501 = _login(c_501, "accountant_a")
    tok_mgr_501 = _login(c_501, "manager_a")

    assert c_501.post(
        "/api/v1/runs/RUN-HTTP-501/decision",
        json={"package_hash": hash_501, "approved": True, "reason": "ok"},
        headers={"Authorization": f"Bearer {tok_mgr_501}"},
    ).status_code == 200

    res_501 = c_501.post(
        "/api/v1/runs/RUN-HTTP-501/commit",
        json={"package_hash": hash_501},
        headers={"Authorization": f"Bearer {tok_acc_501}", "Idempotency-Key": "idem-501"},
    )
    assert res_501.status_code == 501
    assert res_501.json()["code"] == "NOT_IMPLEMENTED"
