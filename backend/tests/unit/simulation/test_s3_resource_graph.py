"""Sprint 3 (BE-11 Part A) tests: resource graph, coupling, balances, and localization."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from dataguard.core import (
    Action,
    ActionKind,
    EffectivePolicy,
    Plan,
    TaskGoal,
    TaskScope,
    Violation,
    ViolationCode,
    ViolationStage,
    WriteToolName,
)
from dataguard.db.connection import create_readonly_snapshot
from dataguard.db.seed import DEMO_TENANT_ID, seed_demo_database
from dataguard.simulation.resources import (
    analyze_plan_resources,
    localize_impacted_actions,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
DATASETS_DIR = REPO_ROOT / "datasets"


@pytest.fixture()
def seeded_db_path(tmp_path: Path) -> Path:
    db_path = tmp_path / "domain.sqlite"
    seed_demo_database(db_path, DATASETS_DIR)
    return db_path


@pytest.fixture()
def scope_a() -> TaskScope:
    return TaskScope(
        task_id="TASK-S3-RES",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
        date_start=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        date_end_exclusive=datetime(2026, 12, 31, 0, 0, tzinfo=UTC),
        goals=[
            TaskGoal(
                goal_id="G-A",
                description="Reconcile A101-A104",
                required=True,
                target_entity_ids=["A101", "A102", "A103", "A104"],
                allow_partial=True,
            )
        ],
        allow_partial_completion=True,
    )


@pytest.fixture()
def policy_a() -> EffectivePolicy:
    return EffectivePolicy(
        policy_id="pol-s3",
        version=1,
        policy_hash="hash-pol-s3",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
    )


def _make_two_component_plan() -> Plan:
    """P100 funds A101/A102/A103 (no DAG edges between them!); P101 funds A104."""
    return Plan(
        plan_id="PLAN-S3-TWO-COMP",
        task_id="TASK-S3-RES",
        goal_refs=["G-A"],
        actions=[
            Action(
                action_id="alloc_a101",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="alloc_a102",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="alloc_a103",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 150_000},
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="paid_a101",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="alloc_a104",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P101-A104"],
            ),
            Action(
                action_id="paid_a104",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A104", "status": "Paid"},
                depends_on=["alloc_a104"],
                evidence_ids=["EV-P101-A104"],
            ),
        ],
    )


def test_shared_payment_group_is_single_coupled_component_and_scoped_strictly(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    scope_a: TaskScope,
) -> None:
    conn = create_readonly_snapshot(seeded_db_path)
    try:
        analysis = analyze_plan_resources(conn, _make_two_component_plan(), policy_a, scope_a)

        # Exactly 2 components: {P100 group: A101/A102/A103 + paid_a101} and {P101 group: A104}
        assert len(analysis.components) == 2
        assert analysis.global_budget_coupled is True

        p100_comp = next(c for c in analysis.components if "P100" in c.payment_ids)
        p101_comp = next(c for c in analysis.components if "P101" in c.payment_ids)
        assert set(p100_comp.action_ids) == {
            "alloc_a101",
            "alloc_a102",
            "alloc_a103",
            "paid_a101",
        }
        assert set(p101_comp.action_ids) == {"alloc_a104", "paid_a104"}

        # Mandatory dependency inferred for paid_a101 -> alloc_a101
        assert analysis.inferred_dependencies["paid_a101"] == ["alloc_a101"]
        assert any(e.edge_kind == "SHARED_PAYMENT" for e in analysis.edges)

        # Strictly scoped to Branch A (no Branch B/C leakage)
        assert set(analysis.payment_balances.keys()) == {"P100", "P101"}
        assert set(analysis.order_outstandings.keys()) == {"A101", "A102", "A103", "A104"}
        assert analysis.payment_balances["P100"].available_vnd == 600_000
        assert analysis.payment_balances["P101"].available_vnd == 200_000

        # Eligible links derived strictly from SQLite evidence (only Branch A)
        pairs = {
            (lk.payment_id, lk.order_id): lk.remaining_bound_vnd for lk in analysis.eligible_links
        }
        assert pairs == {
            ("P100", "A101"): 250_000,
            ("P100", "A102"): 200_000,
            ("P100", "A103"): 150_000,
            ("P101", "A104"): 200_000,
        }
    finally:
        conn.close()


def test_reversal_removes_payment_availability_and_eligible_link(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    scope_a: TaskScope,
) -> None:
    conn = create_readonly_snapshot(seeded_db_path)
    try:
        conn.execute("UPDATE payments SET effective_status = 'Reversed' WHERE payment_id = 'P101'")
        analysis = analyze_plan_resources(conn, _make_two_component_plan(), policy_a, scope_a)
        assert analysis.payment_balances["P101"].available_vnd == 0
        assert all(lk.payment_id != "P101" for lk in analysis.eligible_links)
    finally:
        conn.close()


def test_localize_impacted_actions_separates_independent_safe_component(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    scope_a: TaskScope,
) -> None:
    conn = create_readonly_snapshot(seeded_db_path)
    try:
        analysis = analyze_plan_resources(conn, _make_two_component_plan(), policy_a, scope_a)
        p100_comp = next(c for c in analysis.components if "P100" in c.payment_ids)
        p101_comp = next(c for c in analysis.components if "P101" in c.payment_ids)

        # Case 1: Fault on P101 -> only A104 component coupled; P100 component is safely separable
        p101_viol = Violation(
            code=ViolationCode.PAYMENT_NOT_CONFIRMED,
            stage=ViolationStage.VERIFICATION,
            action_id="alloc_a104",
            rule_id="payment_exists_confirmed",
            resource_keys=["payment:P101"],
            sanitized_detail="P101 reversed.",
        )
        loc_p101 = localize_impacted_actions(analysis, [p101_viol])
        assert loc_p101["faulty_action_ids"] == ["alloc_a104"]
        assert loc_p101["transitive_descendant_ids"] == ["paid_a104"]
        assert loc_p101["coupled_component_ids"] == [p101_comp.component_id]
        assert loc_p101["independent_safe_component_ids"] == [p100_comp.component_id]

        # Case 2: Fault on P100 -> all 4 P100-component actions coupled (including paid_a101!)
        p100_viol = Violation(
            code=ViolationCode.PAYMENT_OVER_ALLOCATED,
            stage=ViolationStage.VERIFICATION,
            action_id="alloc_a103",
            rule_id="R04_PAYMENT_BALANCE_CAP",
            resource_keys=["payment:P100"],
            magnitude=200_000,
            sanitized_detail="P100 over-allocated.",
        )
        loc_p100 = localize_impacted_actions(analysis, [p100_viol])
        assert set(loc_p100["coupled_action_ids"]) == {
            "alloc_a101",
            "alloc_a102",
            "alloc_a103",
            "paid_a101",
        }
        assert loc_p100["independent_safe_component_ids"] == [p101_comp.component_id]
    finally:
        conn.close()
