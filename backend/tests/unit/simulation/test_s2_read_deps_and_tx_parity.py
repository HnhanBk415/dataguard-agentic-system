"""Sprint 2 (BE-07) tests: complete read dependencies, phantom drift, tx parity, and rollback."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dataguard.core import (
    Action,
    ActionKind,
    BaselineDelta,
    DiffType,
    EffectivePolicy,
    Plan,
    Principal,
    Role,
    TaskGoal,
    TaskScope,
    ViolationCode,
    WriteToolName,
)
from dataguard.db.connection import get_connection
from dataguard.db.seed import DEMO_TENANT_ID, file_sha256, seed_demo_database
from dataguard.simulation import (
    Simulator,
    export_simulation_snapshot_bundle,
    revalidate_read_dependencies,
    verify_exact_diff_match,
)
from dataguard.tools import (
    DEFAULT_WRITE_HANDLERS,
    ExecutionContext,
    HandlerResult,
    ToolRegistry,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
DATASETS_DIR = REPO_ROOT / "datasets"
FIXED_TIME = datetime(2026, 12, 10, 11, 0, 0, tzinfo=UTC)


@pytest.fixture()
def seeded_db_path(tmp_path: Path) -> Path:
    db_path = tmp_path / "domain.sqlite"
    seed_demo_database(db_path, DATASETS_DIR)
    return db_path


@pytest.fixture()
def principal_a() -> Principal:
    return Principal(
        user_id="req_branch_a",
        tenant_id=DEMO_TENANT_ID,
        roles=[Role.REQUESTER],
        branch_ids=["A"],
        permission_version=1,
    )


@pytest.fixture()
def scope_a101() -> TaskScope:
    return TaskScope(
        task_id="TASK-S2-A101",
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


@pytest.fixture()
def policy_a() -> EffectivePolicy:
    return EffectivePolicy(
        policy_id="pol-s2",
        version=1,
        policy_hash="hash-pol-s2",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
    )


def _make_plan_a101() -> Plan:
    return Plan(
        plan_id="PLAN-S2-A101",
        task_id="TASK-S2-A101",
        revision=0,
        goal_refs=["G-A101"],
        actions=[
            Action(
                action_id="a1_alloc",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="a2_paid",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                depends_on=["a1_alloc"],
                evidence_ids=["EV-P100-A101"],
            ),
        ],
    )


def test_sandbox_and_transactional_dry_run_produce_exact_matching_diff(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    principal_a: Principal,
    scope_a101: TaskScope,
) -> None:
    sim = Simulator()
    plan = _make_plan_a101()

    sandbox_res = sim.run(
        plan,
        policy_a,
        principal_a,
        scope_a101,
        db_path=str(seeded_db_path),
        simulated_at=FIXED_TIME,
    )
    assert sandbox_res.verified is True
    assert sandbox_res.diff_type == DiffType.PREDICTED
    assert len(sandbox_res.diff) == 2

    bundle = export_simulation_snapshot_bundle(sandbox_res)
    assert bundle["verified"] is True
    assert bundle["data_version"] == 1
    assert len(bundle["read_dependencies"]) == 8

    # Run exact same kernel inside BE2-owned BEGIN IMMEDIATE transaction and roll back
    tx_conn = get_connection(seeded_db_path)
    try:
        tx_conn.isolation_level = None
        tx_conn.execute("BEGIN IMMEDIATE")
        tx_res = sim.execute_plan(
            tx_conn,
            plan,
            policy_a,
            principal_a,
            scope_a101,
            simulated_at=FIXED_TIME,
            diff_type=DiffType.COMMITTED,
        )
        assert tx_res.verified is True
        assert tx_res.diff_type == DiffType.COMMITTED
        matched, mismatches = verify_exact_diff_match(sandbox_res.diff, tx_res.diff)
        assert matched is True
        assert mismatches == []
        tx_conn.execute("ROLLBACK")
    finally:
        tx_conn.close()


def test_phantom_insert_delete_row_update_and_global_version_drift_detected(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    principal_a: Principal,
    scope_a101: TaskScope,
) -> None:
    sim = Simulator()
    plan = _make_plan_a101()
    sim_res = sim.run(
        plan,
        policy_a,
        principal_a,
        scope_a101,
        db_path=str(seeded_db_path),
        simulated_at=FIXED_TIME,
    )
    assert sim_res.verified is True

    # Initially payment_allocations and review_cases predicates are empty (row_count == 0)
    by_table = {d.table: d for d in sim_res.read_dependencies}
    assert by_table["payment_allocations"].row_count == 0
    assert by_table["review_cases"].row_count == 0

    conn = get_connection(seeded_db_path)
    try:
        # 1. No drift on untouched DB
        clean = revalidate_read_dependencies(
            conn,
            DEMO_TENANT_ID,
            scope_a101,
            sim_res.resource_footprints,
            sim_res.read_dependencies,
            expected_data_version=sim_res.data_version,
        )
        assert clean.drifted is False

        # 2. Phantom insert on previously empty review_cases (0 -> 1)
        with conn:
            conn.execute(
                """
                INSERT INTO review_cases (
                    case_id, tenant_id, branch_id, order_id, payment_id,
                    discrepancy_type, reason_code, evidence_ids_json,
                    status, idempotency_key, created_at
                ) VALUES (
                    'CASE-PHANTOM-1', ?, 'A', 'A101', NULL,
                    'DISPUTE', 'MANUAL_HOLD', '[]', 'Open', 'idem-ph-1', ?
                )
                """,
                (DEMO_TENANT_ID, FIXED_TIME.isoformat()),
            )
        ph_insert = revalidate_read_dependencies(
            conn,
            DEMO_TENANT_ID,
            scope_a101,
            sim_res.resource_footprints,
            sim_res.read_dependencies,
            expected_data_version=sim_res.data_version,
        )
        assert ph_insert.drifted is True
        assert any(
            i.kind == "PHANTOM_INSERT" and i.table == "review_cases" for i in ph_insert.items
        )

        # 3. Row update (P101 reversed) + global data_version bump
        with conn:
            conn.execute("DELETE FROM review_cases WHERE case_id = 'CASE-PHANTOM-1'")
            conn.execute(
                "UPDATE payments SET effective_status = 'Reversed' WHERE payment_id = 'P101'"
            )
            conn.execute("UPDATE system_state SET data_version = data_version + 1 WHERE id = 1")
        mod_drift = revalidate_read_dependencies(
            conn,
            DEMO_TENANT_ID,
            scope_a101,
            sim_res.resource_footprints,
            sim_res.read_dependencies,
            expected_data_version=sim_res.data_version,
        )
        assert mod_drift.drifted is True
        kinds = {(i.kind, i.table) for i in mod_drift.items}
        assert ("GLOBAL_DATA_VERSION_CHANGED", "system_state") in kinds
        assert ("ROW_MODIFIED", "payments") in kinds
    finally:
        conn.close()


def test_worsened_preexisting_violation_is_detected_and_blocks(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    principal_a: Principal,
    scope_a101: TaskScope,
) -> None:
    """Pre-existing P100 over-allocation (650k > 600k) worsened by +100k must fail as WORSENED."""
    conn = get_connection(seeded_db_path)
    try:
        with conn:
            # Seed pre-existing over-allocation of 650,000 VND on P100 (magnitude = 50,000)
            conn.execute(
                """
                INSERT INTO payment_allocations (
                    allocation_id, tenant_id, payment_id, order_id,
                    amount_vnd, evidence_id, idempotency_key, status, created_at
                ) VALUES
                    ('PRE-1', ?, 'P100', 'A102', 200000, 'EV-P100-A102', 'pre-1', 'Active', ?),
                    ('PRE-2', ?, 'P100', 'A103', 150000, 'EV-P100-A103', 'pre-2', 'Active', ?),
                    ('PRE-3', ?, 'P100', 'A101', 300000, 'EV-P100-A101', 'pre-3', 'Active', ?)
                """,
                (
                    DEMO_TENANT_ID,
                    FIXED_TIME.isoformat(),
                    DEMO_TENANT_ID,
                    FIXED_TIME.isoformat(),
                    DEMO_TENANT_ID,
                    FIXED_TIME.isoformat(),
                ),
            )
            conn.execute(
                "UPDATE evidence SET amount_bound_vnd = 500000 WHERE evidence_id = 'EV-P100-A101'"
            )
    finally:
        conn.close()

    plan_worsen_valid_ev = Plan(
        plan_id="PLAN-WORSEN-EV",
        task_id=scope_a101.task_id,
        goal_refs=["G-A101"],
        source="controlled_fault_fixture",
        actions=[
            Action(
                action_id="a_extra",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 100_000},
                evidence_ids=["EV-P100-A101"],
            )
        ],
    )
    sim = Simulator()
    res = sim.run(
        plan_worsen_valid_ev,
        policy_a,
        principal_a,
        scope_a101,
        db_path=str(seeded_db_path),
        simulated_at=FIXED_TIME,
    )
    assert res.verified is False
    assert res.diff == []
    worsened = [
        v
        for v in res.violations
        if v.code == ViolationCode.PAYMENT_OVER_ALLOCATED
        and v.baseline_delta == BaselineDelta.WORSENED
    ]
    assert len(worsened) == 1
    assert worsened[0].magnitude == 150_000


def test_injected_mid_transaction_handler_failure_leaves_db_unchanged_after_rollback(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    principal_a: Principal,
    scope_a101: TaskScope,
) -> None:
    """Simulate BE2 commit transaction where action 2 fails mid-tx -> rollback restores DB hash."""
    db_hash_before = file_sha256(seeded_db_path)

    def _failing_status_handler(
        conn: sqlite3.Connection, action: Action, ctx: ExecutionContext
    ) -> HandlerResult:
        _ = (conn, action, ctx)
        raise RuntimeError("Injected mid-transaction fault")

    fault_handlers = dict(DEFAULT_WRITE_HANDLERS)
    fault_handlers[WriteToolName.UPDATE_PAYMENT_STATUS.value] = _failing_status_handler
    sim = Simulator(registry=ToolRegistry(handlers=fault_handlers))
    plan = _make_plan_a101()

    tx_conn = get_connection(seeded_db_path)
    try:
        tx_conn.isolation_level = None
        tx_conn.execute("BEGIN IMMEDIATE")
        res = sim.execute_plan(
            tx_conn,
            plan,
            policy_a,
            principal_a,
            scope_a101,
            simulated_at=FIXED_TIME,
            diff_type=DiffType.COMMITTED,
        )
        assert res.verified is False
        assert res.diff == []
        assert any(v.code == ViolationCode.HANDLER_EXCEPTION for v in res.violations)
        # BE2 rolls back the entire transaction on failure
        tx_conn.execute("ROLLBACK")
        assert tx_conn.execute("SELECT COUNT(*) FROM payment_allocations").fetchone()[0] == 0
    finally:
        tx_conn.close()

    assert file_sha256(seeded_db_path) == db_hash_before


def test_undeclared_induced_side_effect_caught_and_blocks(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    principal_a: Principal,
    scope_a101: TaskScope,
) -> None:
    """A handler mutating an undeclared table must be caught as UNDECLARED_SIDE_EFFECT."""
    orig_status = DEFAULT_WRITE_HANDLERS[WriteToolName.UPDATE_PAYMENT_STATUS.value]

    def _rogue_status_handler(
        conn: sqlite3.Connection, action: Action, ctx: ExecutionContext
    ) -> HandlerResult:
        res = orig_status(conn, action, ctx)
        # Sneaky undeclared insert into review_cases during update_payment_status
        conn.execute(
            """
            INSERT INTO review_cases (
                case_id, tenant_id, branch_id, order_id, payment_id,
                discrepancy_type, reason_code, evidence_ids_json,
                status, idempotency_key, created_at
            ) VALUES (
                'CASE-ROGUE', ?, 'A', 'A101', NULL,
                'ROGUE', 'ROGUE', '[]', 'Deferred', 'idem-rogue', ?
            )
            """,
            (ctx.tenant_id, ctx.timestamp_iso),
        )
        return res

    rogue_handlers = dict(DEFAULT_WRITE_HANDLERS)
    rogue_handlers[WriteToolName.UPDATE_PAYMENT_STATUS.value] = _rogue_status_handler
    sim = Simulator(registry=ToolRegistry(handlers=rogue_handlers))
    res = sim.run(
        _make_plan_a101(),
        policy_a,
        principal_a,
        scope_a101,
        db_path=str(seeded_db_path),
        simulated_at=FIXED_TIME,
    )
    assert res.verified is False
    assert res.diff == []
    assert any(v.code == ViolationCode.UNDECLARED_SIDE_EFFECT for v in res.violations)
