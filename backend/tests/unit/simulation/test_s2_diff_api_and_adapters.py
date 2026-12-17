"""Sprint 2 (BE-07) tests: GET /runs/{id}/plans/{rev}/diff and BE4/BE1 trace adapters."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dataguard.api.app import create_app
from dataguard.core import (
    Action,
    ActionKind,
    DiffType,
    EffectivePolicy,
    Plan,
    Principal,
    Role,
    RunOutcome,
    RunStatus,
    SimulationResult,
    TaskGoal,
    TaskScope,
    WriteToolName,
)
from dataguard.core.settings import load_settings
from dataguard.db.connection import get_connection
from dataguard.db.seed import DEMO_TENANT_ID, seed_demo_database
from dataguard.simulation import Simulator
from dataguard.simulation.adapters import (
    RunNotFoundOrOutOfScopeError,
    SimulationTraceAdapter,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
DATASETS_DIR = REPO_ROOT / "datasets"
FIXED_TIME = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
DEMO_PASSWORD = "dataguard-demo-2026"


def _login(client: TestClient, username: str) -> dict[str, str]:
    res = client.post(
        "/api/v1/session",
        json={"username": username, "password": DEMO_PASSWORD},
    )
    assert res.status_code == 200, res.text
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _seed_simulated_run(
    db_path: Path,
    *,
    run_id: str,
    status: RunStatus,
    sim_result: SimulationResult,
    branch_ids: list[str],
    committed: bool = False,
) -> None:
    outcome = RunOutcome(
        run_id=run_id,
        status=status,
        revision=sim_result.revision,
        violations=sim_result.violations,
        diff=sim_result.diff if sim_result.verified else [],
        package_hash="pkg-hash-001" if sim_result.verified else None,
    )
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO workflow_runs (
                    run_id, parent_run_id, tenant_id, branch_ids_json, requester_id,
                    status, revision, plan_json, scope_json, policy_json,
                    simulation_json, outcome_json, package_hash,
                    idempotency_key, input_hash, created_at, updated_at
                ) VALUES (
                    ?, NULL, ?, ?, 'acc_branch_ab',
                    ?, ?, NULL, NULL, NULL,
                    ?, ?, ?,
                    NULL, NULL, ?, ?
                )
                """,
                (
                    run_id,
                    DEMO_TENANT_ID,
                    json.dumps(branch_ids),
                    status.value,
                    sim_result.revision,
                    sim_result.model_dump_json(),
                    outcome.model_dump_json(),
                    outcome.package_hash,
                    FIXED_TIME.isoformat(),
                    FIXED_TIME.isoformat(),
                ),
            )
            if committed:
                conn.execute(
                    """
                    INSERT INTO approval_packages (
                        package_id, package_hash, run_id, plan_id, revision,
                        plan_hash, diff_hash, read_deps_hash, goal_refs_json,
                        requester_id, tenant_id, branch_ids_json, versions_json,
                        db_identity, simulated_at, expires_at, invalidated,
                        invalidation_reason, created_at
                    ) VALUES (
                        'PKG-001', 'pkg-hash-001', ?, ?, ?,
                        'ph', 'dh', 'rh', '["G-A101"]',
                        'acc_branch_ab', ?, ?, '{}',
                        'dataguard-demo-coffee-001', ?, ?, 0,
                        NULL, ?
                    )
                    """,
                    (
                        run_id,
                        sim_result.plan_id,
                        sim_result.revision,
                        DEMO_TENANT_ID,
                        json.dumps(branch_ids),
                        FIXED_TIME.isoformat(),
                        FIXED_TIME.isoformat(),
                        FIXED_TIME.isoformat(),
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO commit_receipts (
                        receipt_id, run_id, package_hash, tenant_id,
                        idempotency_key, request_hash, committed_by, committed_at,
                        data_version_before, data_version_after,
                        committed_diff_json, status, audit_head_hash
                    ) VALUES (
                        'RCPT-001', ?, 'pkg-hash-001', ?,
                        'idem-commit-1', 'req-hash', 'mgr_branch_a', ?,
                        1, 2, ?, 'COMMITTED', 'audit-head-1'
                    )
                    """,
                    (
                        run_id,
                        DEMO_TENANT_ID,
                        FIXED_TIME.isoformat(),
                        json.dumps([c.model_dump(mode="json") for c in sim_result.diff]),
                    ),
                )
    finally:
        conn.close()


def _run_branch_a_simulation(db_path: Path) -> SimulationResult:
    principal = Principal(
        user_id="acc_branch_ab",
        tenant_id=DEMO_TENANT_ID,
        roles=[Role.REQUESTER],
        branch_ids=["A"],
        permission_version=1,
    )
    scope = TaskScope(
        task_id="TASK-DIFF-API",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
        date_start=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        date_end_exclusive=datetime(2026, 12, 31, 0, 0, tzinfo=UTC),
        goals=[
            TaskGoal(
                goal_id="G-A101",
                description="Reconcile A101",
                required=True,
                target_entity_ids=["A101"],
            )
        ],
    )
    policy = EffectivePolicy(
        policy_id="pol-api",
        version=1,
        policy_hash="hash-pol-api",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
    )
    plan = Plan(
        plan_id="PLAN-DIFF-API",
        task_id="TASK-DIFF-API",
        revision=1,
        goal_refs=["G-A101"],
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
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                depends_on=["a1"],
                evidence_ids=["EV-P100-A101"],
            ),
        ],
    )
    return Simulator().run(
        plan,
        policy,
        principal,
        scope,
        db_path=str(db_path),
        simulated_at=FIXED_TIME,
    )


def test_diff_endpoint_predicted_committed_auth_and_scope_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "diff_api.sqlite"
    seed_demo_database(db_path, DATASETS_DIR)
    sim_res = _run_branch_a_simulation(db_path)
    assert sim_res.verified is True

    _seed_simulated_run(
        db_path,
        run_id="RUN-PRED-1",
        status=RunStatus.AWAITING_APPROVAL,
        sim_result=sim_res,
        branch_ids=["A"],
        committed=False,
    )
    _seed_simulated_run(
        db_path,
        run_id="RUN-COMM-1",
        status=RunStatus.COMMITTED,
        sim_result=sim_res,
        branch_ids=["A"],
        committed=True,
    )

    settings = load_settings(db_path=db_path)
    client = TestClient(create_app(settings))

    # 1. Unauthenticated -> 401
    unauth = client.get("/api/v1/runs/RUN-PRED-1/plans/1/diff")
    assert unauth.status_code == 401

    headers_a = _login(client, "manager_a")
    headers_c = _login(client, "accountant_c")

    # 2. Authorized branch A manager fetches PREDICTED diff
    pred_resp = client.get("/api/v1/runs/RUN-PRED-1/plans/1/diff", headers=headers_a)
    assert pred_resp.status_code == 200, pred_resp.text
    pred_body = pred_resp.json()
    assert pred_body["run_id"] == "RUN-PRED-1"
    assert pred_body["revision"] == 1
    assert pred_body["diff_type"] == DiffType.PREDICTED.value
    assert pred_body["verified"] is True
    assert len(pred_body["changes"]) == 2

    # 3. Authorized branch A manager fetches COMMITTED diff
    comm_resp = client.get("/api/v1/runs/RUN-COMM-1/plans/1/diff", headers=headers_a)
    assert comm_resp.status_code == 200, comm_resp.text
    comm_body = comm_resp.json()
    assert comm_body["diff_type"] == DiffType.COMMITTED.value
    assert comm_body["verified"] is True
    assert len(comm_body["changes"]) == 2

    # 4. Out-of-scope branch C user gets 404 (no existence or data leakage)
    cross_resp = client.get("/api/v1/runs/RUN-PRED-1/plans/1/diff", headers=headers_c)
    assert cross_resp.status_code == 404
    assert "A101" not in cross_resp.text

    # 5. Wrong revision or nonexistent run -> 404
    wrong_rev = client.get("/api/v1/runs/RUN-PRED-1/plans/99/diff", headers=headers_a)
    assert wrong_rev.status_code == 404
    missing_run = client.get("/api/v1/runs/RUN-NOPE/plans/1/diff", headers=headers_a)
    assert missing_run.status_code == 404


def test_trace_and_report_adapters_respect_scope_and_basis(tmp_path: Path) -> None:
    db_path = tmp_path / "adapters.sqlite"
    seed_demo_database(db_path, DATASETS_DIR)
    sim_res = _run_branch_a_simulation(db_path)

    _seed_simulated_run(
        db_path,
        run_id="RUN-ADAPT-SIM",
        status=RunStatus.AWAITING_APPROVAL,
        sim_result=sim_res,
        branch_ids=["A"],
        committed=False,
    )
    _seed_simulated_run(
        db_path,
        run_id="RUN-ADAPT-COMM",
        status=RunStatus.COMMITTED,
        sim_result=sim_res,
        branch_ids=["A"],
        committed=True,
    )

    principal_a = Principal(
        user_id="mgr_branch_a",
        tenant_id=DEMO_TENANT_ID,
        roles=[Role.APPROVER],
        branch_ids=["A"],
        permission_version=1,
    )
    principal_c = Principal(
        user_id="acc_branch_c",
        tenant_id=DEMO_TENANT_ID,
        roles=[Role.REQUESTER],
        branch_ids=["C"],
        permission_version=1,
    )

    adapter = SimulationTraceAdapter()
    conn = get_connection(db_path, read_only=True)
    try:
        # BE4 trace adapter
        trace_payload = adapter.get_scoped_simulation_trace(conn, principal_a, "RUN-ADAPT-SIM")
        assert trace_payload["verified"] is True
        assert trace_payload["revision"] == 1
        assert len(trace_payload["steps"]) == 2

        # BE1 report diff summary: SIMULATED_ONLY vs COMMITTED
        sim_summary = adapter.get_scoped_report_diff_summary(conn, principal_a, "RUN-ADAPT-SIM")
        assert sim_summary["basis"] == "SIMULATED_ONLY"
        assert sim_summary["total_allocated_vnd"] == 250_000
        assert sim_summary["allocated_by_order"] == {"A101": 250_000}
        assert sim_summary["status_by_order"] == {"A101": "Paid"}
        assert sim_summary["evidence_ids"] == ["EV-P100-A101"]

        comm_summary = adapter.get_scoped_report_diff_summary(conn, principal_a, "RUN-ADAPT-COMM")
        assert comm_summary["basis"] == "COMMITTED"
        assert comm_summary["total_allocated_vnd"] == 250_000

        # Cross-branch denial for both adapters
        with pytest.raises(RunNotFoundOrOutOfScopeError):
            adapter.get_scoped_simulation_trace(conn, principal_c, "RUN-ADAPT-SIM")
        with pytest.raises(RunNotFoundOrOutOfScopeError):
            adapter.get_scoped_report_diff_summary(conn, principal_c, "RUN-ADAPT-COMM")
    finally:
        conn.close()
