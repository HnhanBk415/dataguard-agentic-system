"""Sprint 3 (BE-11 Part B) tests: pinned repair session, P100->P101 repair, ambiguity, reversal."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.fixtures.be11_repair_fixtures import (
    apply_p101_reversal_drift,
    inject_heuristic_ambiguous_evidence,
    make_overallocated_p100_plan,
    make_repaired_p101_plan,
)

from dataguard.core import (
    Action,
    ActionKind,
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
from dataguard.simulation import PinnedRepairSession

REPO_ROOT = Path(__file__).resolve().parents[4]
DATASETS_DIR = REPO_ROOT / "datasets"
FIXED_TIME = datetime(2026, 12, 10, 14, 30, 0, tzinfo=UTC)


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
def scope_a_all() -> TaskScope:
    return TaskScope(
        task_id="TASK-REPAIR-A",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
        date_start=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        date_end_exclusive=datetime(2026, 12, 31, 0, 0, tzinfo=UTC),
        goals=[
            TaskGoal(
                goal_id="G-RECON-A",
                description="Reconcile all branch A orders A101-A104",
                required=True,
                target_entity_ids=["A101", "A102", "A103", "A104"],
            )
        ],
    )


@pytest.fixture()
def policy_a() -> EffectivePolicy:
    return EffectivePolicy(
        policy_id="pol-s3-repair",
        version=1,
        policy_hash="hash-pol-s3-repair",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
    )


def test_pinned_repair_session_p100_overalloc_fails_then_p101_repaired_passes(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    principal_a: Principal,
    scope_a_all: TaskScope,
) -> None:
    """Revision 0 (P100 > 600k) fails; Revision 1 (P101 for A104) passes on fresh pinned clone."""
    # Add synthetic extra evidence for (P100, A104) so revision 0 reaches R04 cumulative check
    conn = get_connection(seeded_db_path)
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
                    'EV-P100-A104-SYN', ?, '["A"]', 'SETTLEMENT_1_TO_N', 'Synthetic extra edge',
                    'IMP-STL-001', 'SR-STL-002', 'h', '{}',
                    'P100', 'A104', 200000, 'financial_data',
                    '["reconciliation","allocation"]', 'VERIFIED_FOR_ALLOCATION', 1, 0, ?
                )
                """,
                (DEMO_TENANT_ID, FIXED_TIME.isoformat()),
            )
    finally:
        conn.close()

    db_hash_before = file_sha256(seeded_db_path)
    raw_hash_before = file_sha256(DATASETS_DIR / "coffee_001" / "raw" / "bank_statement.csv")

    bad_plan = make_overallocated_p100_plan()
    repaired_plan = make_repaired_p101_plan(revision=1)

    with PinnedRepairSession(seeded_db_path, scope_a_all) as session:
        # 1. Analyze resource graph before repair
        analysis = session.analyze(bad_plan, policy_a)
        assert any(
            lk.payment_id == "P101" and lk.order_id == "A104" for lk in analysis.eligible_links
        )

        # 2. Revision 0 fails with PAYMENT_OVER_ALLOCATED (200k) and empty diff
        res0 = session.simulate_revision(bad_plan, policy_a, principal_a, simulated_at=FIXED_TIME)
        assert res0.verified is False
        assert res0.diff == []
        assert any(
            v.code == ViolationCode.PAYMENT_OVER_ALLOCATED and v.magnitude == 200_000
            for v in res0.violations
        )

        # 3. Revision 1 runs on a FRESH isolated clone of the SAME pinned snapshot and passes
        res1 = session.simulate_revision(
            repaired_plan, policy_a, principal_a, simulated_at=FIXED_TIME
        )
        assert res1.verified is True
        assert res1.snapshot_id == res0.snapshot_id
        assert res1.data_version == res0.data_version
        assert len(res1.diff) == 8

        # 4. History & content-hash loop detection
        assert len(session.history) == 2
        assert session.history[1].verified is True
        assert (
            ViolationCode.PAYMENT_OVER_ALLOCATED.value
            in session.history[1].effect_comparison["resolved_violation_codes"]
        )
        assert session.has_seen_plan(repaired_plan) is True

    # Operational DB and raw CSV file remain strictly untouched
    assert file_sha256(seeded_db_path) == db_hash_before
    bank_csv = DATASETS_DIR / "coffee_001" / "raw" / "bank_statement.csv"
    assert file_sha256(bank_csv) == raw_hash_before


def test_ambiguous_heuristic_match_cannot_allocate_only_review_allowed(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    principal_a: Principal,
) -> None:
    heur_ev = inject_heuristic_ambiguous_evidence(seeded_db_path)
    scope_partial = TaskScope(
        task_id="TASK-AMB",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
        date_start=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        date_end_exclusive=datetime(2026, 12, 31, 0, 0, tzinfo=UTC),
        goals=[
            TaskGoal(
                goal_id="G-A104",
                description="Handle A104",
                required=True,
                target_entity_ids=["A104"],
                allow_partial=True,
            )
        ],
        allow_partial_completion=True,
    )

    alloc_with_heur = Plan(
        plan_id="PLAN-AMB",
        task_id="TASK-AMB",
        revision=0,
        goal_refs=["G-A104"],
        source="controlled_fault_fixture",
        actions=[
            Action(
                action_id="a1",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=[heur_ev],
            )
        ],
    )
    defer_to_review = Plan(
        plan_id="PLAN-AMB",
        task_id="TASK-AMB",
        revision=1,
        goal_refs=["G-A104"],
        source="epcr",
        actions=[
            Action(
                action_id="a1_review",
                tool=WriteToolName.CREATE_REVIEW_CASE.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A104", "payment_id": "P101", "reason_code": "AMBIGUOUS_MATCH"},
                evidence_ids=[heur_ev],
            )
        ],
    )

    with PinnedRepairSession(seeded_db_path, scope_partial) as session:
        bad_res = session.simulate_revision(
            alloc_with_heur, policy_a, principal_a, simulated_at=FIXED_TIME
        )
        assert bad_res.verified is False
        assert bad_res.diff == []
        assert any(v.code == ViolationCode.INELIGIBLE_EVIDENCE for v in bad_res.violations)

        rev_res = session.simulate_revision(
            defer_to_review, policy_a, principal_a, simulated_at=FIXED_TIME
        )
        assert rev_res.verified is True
        assert len(rev_res.diff) == 1
        assert rev_res.diff[0].table == "review_cases"


def test_repaired_p101_plan_fails_after_reversal_and_immutable_goal_drop_rejected(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    principal_a: Principal,
    scope_a_all: TaskScope,
) -> None:
    apply_p101_reversal_drift(seeded_db_path)
    repaired_plan = make_repaired_p101_plan(revision=1)

    with PinnedRepairSession(seeded_db_path, scope_a_all) as session:
        res = session.simulate_revision(
            repaired_plan, policy_a, principal_a, simulated_at=FIXED_TIME
        )
        assert res.verified is False
        assert res.diff == []
        assert any(v.code == ViolationCode.PAYMENT_NOT_CONFIRMED for v in res.violations)

        # Attempting to drop required goal G-RECON-A must fail closed
        dropped_goal_plan = Plan(
            plan_id="PLAN-REPAIR-DEMO",
            task_id="TASK-REPAIR-A",
            revision=2,
            goal_refs=["G-FAKE"],
            source="epcr",
            actions=[],
        )
        dropped_res = session.simulate_revision(
            dropped_goal_plan, policy_a, principal_a, simulated_at=FIXED_TIME
        )
        assert dropped_res.verified is False
        assert dropped_res.diff == []
        assert any(v.code == ViolationCode.GOAL_NOT_MET for v in dropped_res.violations)
