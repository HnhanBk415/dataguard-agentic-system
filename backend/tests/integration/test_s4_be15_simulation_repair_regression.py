"""Sprint 4 (BE-15) Regression Suite: Stateful Simulation, 5 Repair Operators (Z3), & Parity."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
import z3
from tests.fixtures.be11_repair_fixtures import (
    apply_p101_reversal_drift,
    inject_heuristic_ambiguous_evidence,
    make_overallocated_p100_plan,
)

from dataguard.core import (
    Action,
    ActionKind,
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
    PinnedRepairSession,
    SandboxSnapshot,
    Simulator,
    localize_impacted_actions,
    revalidate_read_dependencies,
    verify_exact_diff_match,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DATASETS_DIR = REPO_ROOT / "datasets"
FIXED_TIME = datetime(2026, 12, 10, 16, 0, 0, tzinfo=UTC)


@pytest.fixture()
def seeded_db_path(tmp_path: Path) -> Path:
    db_path = tmp_path / "be15_regression.sqlite"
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
def policy_a() -> EffectivePolicy:
    return EffectivePolicy(
        policy_id="pol-be15",
        version=1,
        policy_hash="hash-pol-be15",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
    )


def _make_scope(
    task_id: str,
    targets: list[str],
    *,
    allow_partial: bool = False,
) -> TaskScope:
    return TaskScope(
        task_id=task_id,
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
        date_start=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        date_end_exclusive=datetime(2026, 12, 31, 0, 0, tzinfo=UTC),
        goals=[
            TaskGoal(
                goal_id="G-RECON-A",
                description="Reconcile target branch A orders",
                required=True,
                target_entity_ids=targets,
                allow_partial=allow_partial,
            )
        ],
        allow_partial_completion=allow_partial,
    )


def test_be15_independent_expected_balances_and_exact_tx_diff_parity(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    principal_a: Principal,
) -> None:
    """Verify independent expected domain balances, exact sandbox==tx diff, and zero raw drift."""
    db_hash_before = file_sha256(seeded_db_path)
    raw_hashes_before = {
        name: file_sha256(DATASETS_DIR / "coffee_001" / "raw" / name)
        for name in ("pos_orders.csv", "bank_statement.csv", "settlement.csv")
    }

    scope = _make_scope("TASK-BE15-BAL", ["A101", "A102", "A103", "A104"])
    plan = Plan(
        plan_id="PLAN-BE15-HAPPY",
        task_id=scope.task_id,
        goal_refs=["G-RECON-A"],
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
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="a3",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 150_000},
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="a4",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P101-A104"],
            ),
            # Omit explicit depends_on to exercise mandatory dependency inference too
            Action(
                action_id="s1",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="s2",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A102", "status": "Paid"},
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="s3",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A103", "status": "Paid"},
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="s4",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A104", "status": "Paid"},
                evidence_ids=["EV-P101-A104"],
            ),
        ],
    )

    sim = Simulator()
    sandbox_res = sim.run(
        plan,
        policy_a,
        principal_a,
        scope,
        db_path=str(seeded_db_path),
        simulated_at=FIXED_TIME,
    )
    assert sandbox_res.verified is True
    assert len(sandbox_res.diff) == 8

    # Independently verify expected domain totals inside a BE2-style BEGIN IMMEDIATE transaction
    expected_payment_totals = {"P100": 600_000, "P101": 200_000}
    expected_order_statuses = {
        "A101": "Paid",
        "A102": "Paid",
        "A103": "Paid",
        "A104": "Paid",
        "B201": "Pending",
        "C301": "Pending",
    }

    tx_conn = get_connection(seeded_db_path)
    try:
        tx_conn.isolation_level = None
        tx_conn.execute("BEGIN IMMEDIATE")
        tx_res = sim.execute_plan(
            tx_conn,
            plan,
            policy_a,
            principal_a,
            scope,
            simulated_at=FIXED_TIME,
            diff_type=DiffType.COMMITTED,
        )
        assert tx_res.verified is True
        matched, mismatches = verify_exact_diff_match(sandbox_res.diff, tx_res.diff)
        assert matched is True and mismatches == []

        actual_pay_totals = {
            str(r["payment_id"]): int(r["total"])
            for r in tx_conn.execute(
                "SELECT payment_id, SUM(amount_vnd) AS total FROM payment_allocations "
                "WHERE status = 'Active' GROUP BY payment_id"
            ).fetchall()
        }
        assert actual_pay_totals == expected_payment_totals

        actual_statuses = {
            str(r["order_id"]): str(r["payment_status"])
            for r in tx_conn.execute("SELECT order_id, payment_status FROM orders").fetchall()
        }
        assert actual_statuses == expected_order_statuses

        tx_conn.execute("ROLLBACK")
    finally:
        tx_conn.close()

    # Live operational DB and raw CSV files must remain byte-identical
    assert file_sha256(seeded_db_path) == db_hash_before
    for name, expected_hash in raw_hashes_before.items():
        assert file_sha256(DATASETS_DIR / "coffee_001" / "raw" / name) == expected_hash


def test_be15_z3_optimize_replace_and_adjust_operators_on_pinned_session(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    principal_a: Principal,
) -> None:
    """Solve REPLACE (P100->P101) & ADJUST via real z3.Optimize over BE3 ResourceGraphAnalysis."""
    scope = _make_scope("TASK-REPAIR-A", ["A101", "A102", "A103", "A104"])
    bad_plan = make_overallocated_p100_plan(a104_evidence_id="EV-P100-A101")

    with PinnedRepairSession(seeded_db_path, scope) as session:
        # 1. Invalid revision 0 fails
        res0 = session.simulate_revision(bad_plan, policy_a, principal_a, simulated_at=FIXED_TIME)
        assert res0.verified is False
        assert res0.diff == []

        # 2. Export actual resource graph & eligible links from pinned baseline
        analysis = session.analyze(bad_plan, policy_a)

        # 3. Genuine z3.Optimize solving integer allocation vars x_ij over eligible_links
        opt = z3.Optimize()
        x_vars: dict[tuple[str, str], z3.ArithRef] = {}
        ev_map: dict[tuple[str, str], str] = {}
        for lk in analysis.eligible_links:
            var = z3.Int(f"x_{lk.payment_id}_{lk.order_id}")
            x_vars[(lk.payment_id, lk.order_id)] = var
            ev_map[(lk.payment_id, lk.order_id)] = lk.evidence_ids[0]
            opt.add(var >= 0, var <= lk.remaining_bound_vnd)

        for pid, p_state in analysis.payment_balances.items():
            terms = [v for (p, _o), v in x_vars.items() if p == pid]
            if terms:
                opt.add(z3.Sum(terms) <= p_state.available_vnd)

        for oid, o_state in analysis.order_outstandings.items():
            terms = [v for (_p, o), v in x_vars.items() if o == oid]
            if terms:
                opt.add(z3.Sum(terms) == o_state.outstanding_vnd)

        opt.maximize(z3.Sum(list(x_vars.values())))
        assert opt.check() == z3.sat
        model = opt.model()

        # Build repaired revision 1 purely from Z3 model + eligible_links (no hardcoding!)
        repaired_actions: list[Action] = []
        for idx, ((pid, oid), var) in enumerate(sorted(x_vars.items()), start=1):
            amt = model.eval(var).as_long()
            if amt > 0:
                alloc_id = f"rep_alloc_{idx}"
                ev_id = ev_map[(pid, oid)]
                repaired_actions.append(
                    Action(
                        action_id=alloc_id,
                        tool=WriteToolName.ALLOCATE_PAYMENT.value,
                        kind=ActionKind.WRITE,
                        args={"payment_id": pid, "order_id": oid, "amount_vnd": amt},
                        evidence_ids=[ev_id],
                    )
                )
                repaired_actions.append(
                    Action(
                        action_id=f"rep_paid_{idx}",
                        tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                        kind=ActionKind.WRITE,
                        args={"order_id": oid, "status": "Paid"},
                        depends_on=[alloc_id],
                        evidence_ids=[ev_id],
                    )
                )

        repaired_plan = Plan(
            plan_id=bad_plan.plan_id,
            task_id=scope.task_id,
            revision=1,
            goal_refs=bad_plan.goal_refs,
            source="epcr",
            actions=repaired_actions,
        )
        res1 = session.simulate_revision(
            repaired_plan, policy_a, principal_a, simulated_at=FIXED_TIME
        )
        assert res1.verified is True
        assert len(res1.diff) == 8
        assert res1.snapshot_id == res0.snapshot_id


def test_be15_remove_defer_and_split_operators_coupled_vs_independent_components(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    principal_a: Principal,
) -> None:
    """Validate REMOVE closure, DEFER to review, and SPLIT (coupled P100 vs independent A104)."""
    heur_ev = inject_heuristic_ambiguous_evidence(seeded_db_path)
    apply_p101_reversal_drift(seeded_db_path)

    # Full plan with P100 (A101-A103) + invalid/reversed P101 (A104) + optional invalid node
    full_plan = Plan(
        plan_id="PLAN-SPLIT-REG",
        task_id="TASK-SPLIT",
        revision=0,
        goal_refs=["G-RECON-A"],
        source="controlled_fault_fixture",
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
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 200_000},
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="a3",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 150_000},
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="s1",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                depends_on=["a1"],
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="s2",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A102", "status": "Paid"},
                depends_on=["a2"],
                evidence_ids=["EV-P100-A102"],
            ),
            Action(
                action_id="s3",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A103", "status": "Paid"},
                depends_on=["a3"],
                evidence_ids=["EV-P100-A103"],
            ),
            Action(
                action_id="a4_reversed",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=[heur_ev],
                optional=True,
            ),
            Action(
                action_id="s4_descendant",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A104", "status": "Paid"},
                depends_on=["a4_reversed"],
                evidence_ids=[heur_ev],
                optional=True,
            ),
        ],
    )

    # 1. Partial completion allowed -> SPLIT keeps coupled P100 group + REMOVE/DEFER A104 to review
    scope_partial = _make_scope("TASK-SPLIT", ["A101", "A102", "A103", "A104"], allow_partial=True)
    with PinnedRepairSession(seeded_db_path, scope_partial) as session:
        res0 = session.simulate_revision(full_plan, policy_a, principal_a, simulated_at=FIXED_TIME)
        assert res0.verified is False
        assert res0.diff == []

        analysis = session.analyze(full_plan, policy_a)
        loc = localize_impacted_actions(analysis, res0.violations)
        # P100 group is 1 coupled safe component; a4_reversed + s4_descendant are coupled together
        assert {"a4_reversed", "s4_descendant"}.issubset(set(loc["coupled_action_ids"]))
        assert len(loc["independent_safe_component_ids"]) == 1

        # Localizing from the payment-only root violation traces transitive descendant s4_descendant
        root_viols = [
            v for v in res0.violations if v.code == ViolationCode.PAYMENT_NOT_CONFIRMED
        ]
        root_loc = localize_impacted_actions(analysis, root_viols)
        assert root_loc["faulty_action_ids"] == ["a4_reversed"]
        assert root_loc["transitive_descendant_ids"] == ["s4_descendant"]

        safe_actions = [
            a
            for a in full_plan.actions
            if a.action_id not in {"a4_reversed", "s4_descendant"}
        ]
        safe_actions.append(
            Action(
                action_id="defer_a104_review",
                tool=WriteToolName.CREATE_REVIEW_CASE.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A104", "payment_id": "P101", "reason_code": "PAYMENT_REVERSED"},
                evidence_ids=[heur_ev],
            )
        )
        split_deferred_plan = Plan(
            plan_id="PLAN-SPLIT-REG",
            task_id="TASK-SPLIT",
            revision=1,
            goal_refs=["G-RECON-A"],
            source="epcr",
            actions=safe_actions,
        )
        res1 = session.simulate_revision(
            split_deferred_plan, policy_a, principal_a, simulated_at=FIXED_TIME
        )
        assert res1.verified is True
        # 3 allocations + 3 Paid status updates + 1 review_cases insert = 7 row changes
        assert len(res1.diff) == 7

    # 2. Same split/deferred plan MUST FAIL when allow_partial_completion=False (hard goal!)
    scope_strict = _make_scope("TASK-SPLIT", ["A101", "A102", "A103", "A104"], allow_partial=False)
    with PinnedRepairSession(seeded_db_path, scope_strict) as strict_session:
        strict_res = strict_session.simulate_revision(
            split_deferred_plan, policy_a, principal_a, simulated_at=FIXED_TIME
        )
        assert strict_res.verified is False
        assert strict_res.diff == []
        assert any(v.code == ViolationCode.GOAL_NOT_MET for v in strict_res.violations)


def test_be15_negative_regressions_fk_enforcement_and_phantom_drift(
    seeded_db_path: Path,
    policy_a: EffectivePolicy,
    principal_a: Principal,
) -> None:
    """Verify PRAGMA foreign_keys=ON on sandbox clones and phantom drift detection."""
    with SandboxSnapshot(seeded_db_path) as snap:
        clone = snap.clone()
        fk_on = clone.execute("PRAGMA foreign_keys").fetchone()[0]
        assert fk_on == 1
        with pytest.raises(sqlite3.IntegrityError):
            clone.execute(
                """
                INSERT INTO payment_allocations (
                    allocation_id, tenant_id, payment_id, order_id,
                    amount_vnd, evidence_id, idempotency_key, status, created_at
                ) VALUES (
                    'FK-BAD', ?, 'NONEXISTENT-PAY', 'A101',
                    1000, 'EV-P100-A101', 'fk-bad', 'Active', ?
                )
                """,
                (DEMO_TENANT_ID, FIXED_TIME.isoformat()),
            )

    scope = _make_scope("TASK-BE15-DRIFT", ["A101"])
    plan = Plan(
        plan_id="PLAN-BE15-DRIFT",
        task_id=scope.task_id,
        goal_refs=["G-RECON-A"],
        actions=[
            Action(
                action_id="a1",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
            ),
            Action(
                action_id="s1",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                depends_on=["a1"],
                evidence_ids=["EV-P100-A101"],
            ),
        ],
    )
    sim_res = Simulator().run(
        plan,
        policy_a,
        principal_a,
        scope,
        db_path=str(seeded_db_path),
        simulated_at=FIXED_TIME,
    )
    assert sim_res.verified is True

    # Inject a phantom allocation after simulation -> revalidate_read_dependencies must flag drift
    conn = get_connection(seeded_db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO payment_allocations (
                    allocation_id, tenant_id, payment_id, order_id,
                    amount_vnd, evidence_id, idempotency_key, status, created_at
                ) VALUES (
                    'ALLOC-PHANTOM', ?, 'P100', 'A101',
                    50000, 'EV-P100-A101', 'idem-ph-alloc', 'Active', ?
                )
                """,
                (DEMO_TENANT_ID, FIXED_TIME.isoformat()),
            )
        drift = revalidate_read_dependencies(
            conn,
            DEMO_TENANT_ID,
            scope,
            sim_res.resource_footprints,
            sim_res.read_dependencies,
            expected_data_version=sim_res.data_version,
        )
        assert drift.drifted is True
        assert any(
            i.kind == "PHANTOM_INSERT" and i.table == "payment_allocations" for i in drift.items
        )
    finally:
        conn.close()
