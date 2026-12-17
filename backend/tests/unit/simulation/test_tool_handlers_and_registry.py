"""Unit tests for BE-03 typed write handlers and ToolRegistry."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dataguard.core import (
    Action,
    ActionKind,
    Principal,
    Role,
    TaskGoal,
    TaskScope,
    WriteToolName,
)
from dataguard.db.connection import create_readonly_snapshot
from dataguard.db.seed import DEMO_TENANT_ID, seed_demo_database
from dataguard.tools import (
    ExecutionContext,
    ToolRegistry,
    deterministic_id,
    get_default_tool_registry,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
DATASETS_DIR = REPO_ROOT / "datasets"
FIXED_TIME = datetime(2026, 12, 10, 9, 0, 0, tzinfo=UTC)


@pytest.fixture()
def seeded_db_path(tmp_path: Path) -> Path:
    db_path = tmp_path / "domain.sqlite"
    seed_demo_database(db_path, DATASETS_DIR)
    return db_path


@pytest.fixture()
def demo_context() -> ExecutionContext:
    principal = Principal(
        user_id="req_branch_a",
        tenant_id=DEMO_TENANT_ID,
        roles=[Role.REQUESTER],
        branch_ids=["A"],
        permission_version=1,
    )
    scope = TaskScope(
        task_id="TASK-SIM-001",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
        date_start=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        date_end_exclusive=datetime(2026, 12, 31, 0, 0, tzinfo=UTC),
        goals=[
            TaskGoal(
                goal_id="G1",
                description="Reconcile branch A orders",
                required=True,
                target_entity_ids=["A101", "A102", "A103"],
            )
        ],
    )
    return ExecutionContext(
        plan_id="PLAN-001",
        revision=0,
        principal=principal,
        scope=scope,
        simulated_at=FIXED_TIME,
    )


def test_default_registry_binds_all_four_write_tools() -> None:
    registry = get_default_tool_registry()
    assert registry.list_write_tools() == sorted(t.value for t in WriteToolName)
    for tool in WriteToolName:
        entry = registry.get_write_tool(tool.value)
        assert entry.contract.owner == "BE3"
        assert entry.contract.kind == ActionKind.WRITE


def test_allocate_payment_and_update_status_deterministic(
    seeded_db_path: Path,
    demo_context: ExecutionContext,
) -> None:
    registry = get_default_tool_registry()
    alloc_action = Action(
        action_id="a1",
        tool=WriteToolName.ALLOCATE_PAYMENT.value,
        kind=ActionKind.WRITE,
        args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
        evidence_ids=["EV-P100-A101"],
    )
    status_action = Action(
        action_id="a2",
        tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
        kind=ActionKind.WRITE,
        args={"order_id": "A101", "status": "Paid"},
        depends_on=["a1"],
        evidence_ids=["EV-P100-A101"],
    )

    snapshots = []
    for _ in range(2):
        conn = create_readonly_snapshot(seeded_db_path)
        try:
            r1 = registry.execute_action(conn, alloc_action, demo_context)
            r2 = registry.execute_action(conn, status_action, demo_context)
            alloc_row = dict(
                conn.execute(
                    "SELECT * FROM payment_allocations WHERE allocation_id = ?",
                    (r1.metadata["allocation_id"],),
                ).fetchone()
            )
            order_row = dict(
                conn.execute("SELECT * FROM orders WHERE order_id = 'A101'").fetchone()
            )
            snapshots.append((r1, r2, alloc_row, order_row))
        finally:
            conn.close()

    assert snapshots[0] == snapshots[1]
    assert snapshots[0][2]["amount_vnd"] == 250_000
    assert snapshots[0][2]["status"] == "Active"
    assert snapshots[0][3]["payment_status"] == "Paid"
    assert snapshots[0][3]["row_version"] == 2
    assert snapshots[0][3]["updated_at"] == FIXED_TIME.isoformat()


def test_handlers_never_commit_caller_transaction(
    seeded_db_path: Path,
    demo_context: ExecutionContext,
) -> None:
    """Handlers must leave transaction ownership strictly to the caller (BE2 in commit)."""
    registry = get_default_tool_registry()
    conn = create_readonly_snapshot(seeded_db_path)
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        assert conn.in_transaction is True

        action = Action(
            action_id="a1",
            tool=WriteToolName.ALLOCATE_PAYMENT.value,
            kind=ActionKind.WRITE,
            args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
            evidence_ids=["EV-P100-A101"],
        )
        registry.execute_action(conn, action, demo_context)
        # Transaction must still be open so caller can roll back cleanly
        assert conn.in_transaction is True

        conn.execute("ROLLBACK")
        count = conn.execute("SELECT COUNT(*) FROM payment_allocations").fetchone()[0]
        assert count == 0
    finally:
        conn.close()


def test_link_source_record_and_create_review_case(
    seeded_db_path: Path,
    demo_context: ExecutionContext,
) -> None:
    registry = get_default_tool_registry()
    conn = create_readonly_snapshot(seeded_db_path)
    try:
        # Insert an additional unlinked raw source_record for P101 to test linking
        conn.execute(
            """
            INSERT INTO source_records (
                source_record_id, import_id, tenant_id, branch_id, source_hash,
                sheet_name, row_number, record_pk, raw_payload_json, normalized_json, created_at
            ) VALUES (
                'SR-BANK-DUP-P101', 'IMP-BANK-001', ?, 'A', 'hash-dup',
                NULL, 99, 'TXN-BANK-P101', '{}', ?, ?
            )
            """,
            (
                DEMO_TENANT_ID,
                json.dumps({"provider_id": "VCB", "provider_txn_id": "TXN-BANK-P101"}),
                FIXED_TIME.isoformat(),
            ),
        )
        link_action = Action(
            action_id="a_link",
            tool=WriteToolName.LINK_SOURCE_RECORD.value,
            kind=ActionKind.WRITE,
            args={"source_record_id": "SR-BANK-DUP-P101", "payment_id": "P101"},
            evidence_ids=["EV-P101-A104"],
        )
        link_res = registry.execute_action(conn, link_action, demo_context)
        linked = conn.execute(
            "SELECT * FROM payment_source_links WHERE link_id = ?",
            (link_res.metadata["link_id"],),
        ).fetchone()
        assert linked is not None
        assert linked["payment_id"] == "P101"
        assert linked["source_record_id"] == "SR-BANK-DUP-P101"

        review_action = Action(
            action_id="a_rev",
            tool=WriteToolName.CREATE_REVIEW_CASE.value,
            kind=ActionKind.WRITE,
            args={"order_id": "A104", "payment_id": None, "reason_code": "AMBIGUOUS_MATCH"},
            evidence_ids=["EV-P101-A104"],
        )
        rev_res = registry.execute_action(conn, review_action, demo_context)
        case_row = conn.execute(
            "SELECT * FROM review_cases WHERE case_id = ?",
            (rev_res.metadata["case_id"],),
        ).fetchone()
        assert case_row is not None
        assert case_row["branch_id"] == "A"
        assert case_row["status"] == "Open"
        assert case_row["reason_code"] == "AMBIGUOUS_MATCH"
        # Creating a review case never mutates order status to Paid
        order_status = conn.execute(
            "SELECT payment_status FROM orders WHERE order_id = 'A104'"
        ).fetchone()[0]
        assert order_status == "Pending"
    finally:
        conn.close()


def test_compute_footprint_extracts_entities_and_allowed_fields() -> None:
    registry = get_default_tool_registry()
    alloc_action = Action(
        action_id="a1",
        tool=WriteToolName.ALLOCATE_PAYMENT.value,
        kind=ActionKind.WRITE,
        args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
        evidence_ids=["EV-P100-A101"],
    )
    fp = registry.compute_footprint(alloc_action)
    assert fp.payment_ids == ["P100"]
    assert fp.order_ids == ["A101"]
    assert fp.tables_written == ["payment_allocations"]
    assert "payment:P100" in fp.record_keys
    assert "order:A101" in fp.record_keys


def test_registry_rejects_unknown_handler_or_missing_evidence(
    seeded_db_path: Path,
    demo_context: ExecutionContext,
) -> None:
    with pytest.raises(ValueError, match="unknown tool contract"):
        ToolRegistry(handlers={"nonexistent_tool": lambda c, a, x: None})  # type: ignore[arg-type,return-value]

    registry = get_default_tool_registry()
    conn = create_readonly_snapshot(seeded_db_path)
    try:
        action_no_ev = Action(
            action_id="a_no_ev",
            tool=WriteToolName.ALLOCATE_PAYMENT.value,
            kind=ActionKind.WRITE,
            args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
            evidence_ids=[],
        )
        with pytest.raises(ValueError, match="evidence_id"):
            registry.execute_action(conn, action_no_ev, demo_context)
    finally:
        conn.close()


def test_deterministic_id_stable() -> None:
    id1 = deterministic_id("ALLOC", "coffee-001", "P100", "A101", 250_000)
    id2 = deterministic_id("ALLOC", "coffee-001", "P100", "A101", 250_000)
    id3 = deterministic_id("ALLOC", "coffee-001", "P100", "A102", 250_000)
    assert id1 == id2
    assert id1 != id3
    assert id1.startswith("ALLOC-")


def test_source_records_immutability_trigger_active(seeded_db_path: Path) -> None:
    conn = create_readonly_snapshot(seeded_db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="strictly immutable"):
            conn.execute("UPDATE source_records SET record_pk = 'HACKED'")
    finally:
        conn.close()
