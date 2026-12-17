"""TEST-ONLY controlled fault, repair, ambiguous, and drift fixtures for BE-11 (Sprint 3).

NEVER import from src/dataguard/ runtime code. All fault plans are explicitly labeled
`source="controlled_fault_fixture"` per IMPLEMENTATION_PLAN §5 and §8.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from dataguard.core import (
    Action,
    ActionKind,
    Plan,
    WriteToolName,
)
from dataguard.db.connection import get_connection
from dataguard.db.seed import DEMO_TENANT_ID

TEST_ONLY = True
FIXTURE_TIME = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)


def make_overallocated_p100_plan(
    *,
    task_id: str = "TASK-REPAIR-A",
    goal_id: str = "G-RECON-A",
    a104_evidence_id: str = "EV-P100-A104-SYN",
) -> Plan:
    """Controlled fault plan: allocates P100 (600k) across A101-A104 (800k total)."""
    return Plan(
        plan_id="PLAN-REPAIR-DEMO",
        task_id=task_id,
        revision=0,
        goal_refs=[goal_id],
        source="controlled_fault_fixture",
        actions=[
            Action(
                action_id="a1_alloc_a101",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="a2_alloc_a102",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="a3_alloc_a103",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 150_000},
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="a4_alloc_a104_bad",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=[a104_evidence_id],
            ),
            Action(
                action_id="a5_paid_a101",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                depends_on=["a1_alloc_a101"],
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="a6_paid_a102",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A102", "status": "Paid"},
                depends_on=["a2_alloc_a102"],
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="a7_paid_a103",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A103", "status": "Paid"},
                depends_on=["a3_alloc_a103"],
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="a8_paid_a104",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A104", "status": "Paid"},
                depends_on=["a4_alloc_a104_bad"],
                evidence_ids=[a104_evidence_id],
            ),
        ],
    )


def make_repaired_p101_plan(
    *,
    task_id: str = "TASK-REPAIR-A",
    goal_id: str = "G-RECON-A",
    revision: int = 1,
) -> Plan:
    """Repaired candidate plan: replaces A104 allocation from P100 to evidence-backed P101."""
    return Plan(
        plan_id="PLAN-REPAIR-DEMO",
        task_id=task_id,
        revision=revision,
        goal_refs=[goal_id],
        source="epcr",
        actions=[
            Action(
                action_id="a1_alloc_a101",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="a2_alloc_a102",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="a3_alloc_a103",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 150_000},
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="a4_alloc_a104_p101",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P101-A104"],
            ),
            Action(
                action_id="a5_paid_a101",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                depends_on=["a1_alloc_a101"],
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="a6_paid_a102",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A102", "status": "Paid"},
                depends_on=["a2_alloc_a102"],
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="a7_paid_a103",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A103", "status": "Paid"},
                depends_on=["a3_alloc_a103"],
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="a8_paid_a104",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A104", "status": "Paid"},
                depends_on=["a4_alloc_a104_p101"],
                evidence_ids=["EV-P101-A104"],
            ),
        ],
    )


def inject_heuristic_ambiguous_evidence(db_path: Path) -> str:
    """Insert an AMOUNT_DATE_HEURISTIC (REVIEW_ONLY) evidence row for (P101, A104)."""
    ev_id = "EV-HEUR-P101-A104"
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO evidence (
                    evidence_id, tenant_id, branch_scope_json, relation, claim,
                    source_id, source_record_id, source_hash, locator_json,
                    payment_id, order_id, amount_bound_vnd, classification,
                    allowed_uses_json, eligibility, evidence_version, revoked, created_at
                ) VALUES (
                    ?, ?, '["A"]', 'AMOUNT_DATE_HEURISTIC', 'Heuristic amount/date match only',
                    'IMP-BANK-001', 'SR-BANK-004', 'h', '{}',
                    'P101', 'A104', 200000, 'financial_data',
                    '["reconciliation","review"]', 'REVIEW_ONLY', 1, 0, ?
                )
                """,
                (ev_id, DEMO_TENANT_ID, FIXTURE_TIME.isoformat()),
            )
    finally:
        conn.close()
    return ev_id


def apply_p101_reversal_drift(db_path: Path) -> None:
    """Simulate a trusted bank reversal of P101 + global data_version increment."""
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                "UPDATE payments SET effective_status = 'Reversed' WHERE payment_id = 'P101'"
            )
            conn.execute(
                "UPDATE evidence SET eligibility = 'REVOKED', revoked = 1 "
                "WHERE payment_id = 'P101'"
            )
            conn.execute("UPDATE system_state SET data_version = data_version + 1 WHERE id = 1")
    finally:
        conn.close()
