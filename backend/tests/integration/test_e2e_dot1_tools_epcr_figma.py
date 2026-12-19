"""Integration tests for E2E Dot 1: Figma seed, tools, WAITING_HUMAN, resource_effects, EPCR."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from dataguard.core.plan import Action, ActionKind, Plan, WriteToolName
from dataguard.core.policy_model import Principal, Role, TaskGoal, TaskScope
from dataguard.core.settings import load_settings
from dataguard.core.violation import EditOp
from dataguard.db.connection import get_connection
from dataguard.db.seed import DEMO_TENANT_ID
from dataguard.db.seed_figma import FIGMA_DATA_VERSION, seed_figma_demo_database
from dataguard.policy import DefaultPolicyService
from dataguard.repair.loop import run_repair_loop
from dataguard.repair.operators import ALL_REPAIR_OPERATORS, build_defer_edit
from dataguard.simulation.repair_session import PinnedRepairSession


class _SimpleContext:
    def __init__(self, orders: list[dict], payments: list[dict], evidence_ids: list[str]) -> None:
        self.orders = orders
        self.payments = payments
        self.available_evidence_ids = evidence_ids


def test_figma_seed_tools_resource_effects_and_epcr_adjust_flow(tmp_path: Path) -> None:
    db_path = tmp_path / "figma_demo.sqlite"
    info = seed_figma_demo_database(db_path)
    assert info["seeded"] is True
    assert info["data_version"] == FIGMA_DATA_VERSION

    settings = load_settings()
    policy_service = DefaultPolicyService()
    principal = Principal(
        user_id="accountant_a",
        tenant_id=DEMO_TENANT_ID,
        roles=[Role.REQUESTER],
        branch_ids=["A"],
        permission_version=1,
    )
    scope = TaskScope(
        task_id="TASK-FIGMA-NOV",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
        date_start=datetime(2026, 11, 1, 0, 0, tzinfo=UTC),
        date_end_exclusive=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        allow_partial_completion=True,
        goals=[
            TaskGoal(
                goal_id="G-NOV-A",
                description="Đối soát settlement tháng 11 chi nhánh A",
                required=True,
                target_entity_ids=["A101", "A102", "A103"],
                allow_partial=False,
            )
        ],
    )
    effective_policy = policy_service.compile_effective_policy(principal, scope)

    # Plan v1 matching PDF §5: P100 over-allocated by 150,000 VND on A103 (580k vs 430k)
    plan_v1 = Plan(
        plan_id="PLAN-FIGMA-V1",
        task_id=scope.task_id,
        revision=1,
        goal_refs=["G-NOV-A"],
        actions=[
            Action(
                action_id="dup_p105",
                tool=WriteToolName.MARK_DUPLICATE.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P105", "duplicate_of": "P100"},
                evidence_ids=["ev_8815"],
            ),
            Action(
                action_id="fix_a102",
                tool=WriteToolName.FIX_BRANCH.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A102", "branch_id": "A"},
                evidence_ids=["ev_8813"],
            ),
            Action(
                action_id="alloc_1",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 1_500_000},
                depends_on=["fix_a102"],
                evidence_ids=["ev_8812"],
            ),
            Action(
                action_id="alloc_2",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 820_000},
                depends_on=["fix_a102"],
                evidence_ids=["ev_8813"],
            ),
            Action(
                action_id="alloc_3",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 580_000},
                depends_on=["fix_a102"],
                evidence_ids=["ev_8814"],
            ),
            Action(
                action_id="paid_1",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                depends_on=["alloc_1"],
                evidence_ids=["ev_8812"],
            ),
            Action(
                action_id="paid_2",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A102", "status": "Paid"},
                depends_on=["alloc_2"],
                evidence_ids=["ev_8813"],
            ),
            Action(
                action_id="paid_3",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A103", "status": "Paid"},
                depends_on=["alloc_3"],
                evidence_ids=["ev_8814"],
            ),
            Action(
                action_id="review_a108",
                tool=WriteToolName.CREATE_REVIEW_CASE.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A108", "reason_code": "MISSING_EVIDENCE"},
                evidence_ids=[],
                optional=True,
            ),
        ],
    )

    with closing(get_connection(db_path, read_only=True)) as conn:
        decision_v1 = policy_service.check_plan(plan_v1, effective_policy, principal, scope, conn)
        assert len(decision_v1.layers) == 3
        assert len(decision_v1.action_decisions) == len(plan_v1.actions)

    ctx = _SimpleContext(
        orders=[
            {"order_id": "A101"},
            {"order_id": "A102"},
            {"order_id": "A103"},
            {"order_id": "A108"},
        ],
        payments=[{"payment_id": "P100"}, {"payment_id": "P105"}],
        evidence_ids=["ev_8812", "ev_8813", "ev_8814", "ev_8815"],
    )

    with PinnedRepairSession(db_path, scope, policy_service=policy_service) as pinned:
        loop_outcome = run_repair_loop(
            initial_plan=plan_v1,
            pinned=pinned,
            policy=effective_policy,
            principal=principal,
            scope=scope,
            policy_service=policy_service,
            context=ctx,
            settings=settings,
            simulated_at=datetime(2026, 11, 30, 10, 38, tzinfo=UTC),
        )

    assert loop_outcome.verified is True, (
        f"decision={loop_outcome.final_decision.violations}, "
        f"sim={loop_outcome.final_simulation.violations if loop_outcome.final_simulation else None}"
    )
    assert len(loop_outcome.repairs) == 1
    rep = loop_outcome.repairs[0]
    assert any(e.op == EditOp.ADJUST for e in rep.edits)
    assert rep.chosen_index is not None
    assert len(rep.candidates) >= 2
    assert rep.candidates[rep.chosen_index].selected is True

    sim_v2 = loop_outcome.final_simulation
    assert sim_v2 is not None
    assert sim_v2.verified is True

    # Verify resource_effects show cumulative P100 balance reaching 2,750,000 / 2,750,000
    alloc_steps = [s for s in sim_v2.trace if s.tool == WriteToolName.ALLOCATE_PAYMENT.value]
    assert len(alloc_steps) == 3
    assert all(len(s.resource_effects) == 1 for s in alloc_steps)
    assert alloc_steps[-1].resource_effects[0].after_vnd == 2_750_000
    assert alloc_steps[-1].resource_effects[0].remaining_vnd == 0

    # Verify create_review_case produces WAITING_HUMAN and zero review_cases diff
    review_steps = [s for s in sim_v2.trace if s.tool == WriteToolName.CREATE_REVIEW_CASE.value]
    assert len(review_steps) == 1
    assert review_steps[0].status == "WAITING_HUMAN"
    assert review_steps[0].row_changes_count == 0
    assert all(ch.table != "review_cases" for ch in sim_v2.diff)
    assert all(ch.table != "payments" for ch in sim_v2.diff)
    assert any(ch.table == "payment_duplicate_flags" for ch in sim_v2.diff)


def test_all_five_repair_operators_and_defer_builder() -> None:
    assert set(ALL_REPAIR_OPERATORS) == {
        EditOp.REMOVE,
        EditOp.REPLACE,
        EditOp.ADJUST,
        EditOp.DEFER,
        EditOp.SPLIT,
    }
    alloc = Action(
        action_id="alloc_opt",
        tool=WriteToolName.ALLOCATE_PAYMENT.value,
        kind=ActionKind.WRITE,
        args={"payment_id": "P100", "order_id": "A104", "amount_vnd": 640_000},
        evidence_ids=["ev_8812"],
        optional=True,
    )
    defer_edit = build_defer_edit(alloc)
    assert defer_edit.op == EditOp.DEFER
    assert len(defer_edit.replacement_actions) == 1
    assert defer_edit.replacement_actions[0].tool == WriteToolName.CREATE_REVIEW_CASE.value
