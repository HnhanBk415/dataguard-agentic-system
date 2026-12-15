"""Strict validation and DAG invariant tests for Action, Plan, and PlanEdit."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from dataguard.core import Action, ActionKind, Plan, WriteToolName


def _read_action(action_id: str, deps: tuple[str, ...] = ()) -> Action:
    return Action(
        action_id=action_id,
        tool="search_orders",
        kind=ActionKind.READ,
        depends_on=list(deps),
    )


def _alloc_action(
    action_id: str,
    payment_id: str = "P100",
    order_id: str = "A101",
    amount_vnd: int = 250_000,
    deps: tuple[str, ...] = (),
) -> Action:
    return Action(
        action_id=action_id,
        tool=WriteToolName.ALLOCATE_PAYMENT.value,
        kind=ActionKind.WRITE,
        args={"payment_id": payment_id, "order_id": order_id, "amount_vnd": amount_vnd},
        depends_on=list(deps),
        evidence_ids=["EV-P100-A101"],
    )


def test_deterministic_topological_order() -> None:
    plan = Plan(
        plan_id="plan-1",
        task_id="task-1",
        goal_refs=["G1"],
        actions=[_read_action("b", ("a",)), _read_action("c"), _read_action("a")],
    )
    assert [a.action_id for a in plan.topological_order()] == ["a", "b", "c"]


def test_cycle_rejected() -> None:
    with pytest.raises(ValidationError, match="cycle"):
        Plan(
            plan_id="p",
            task_id="t",
            goal_refs=["G1"],
            actions=[_read_action("a", ("b",)), _read_action("b", ("a",))],
        )


def test_self_dependency_rejected() -> None:
    with pytest.raises(ValidationError, match="depend on itself"):
        _read_action("a", ("a",))


def test_duplicate_action_id_and_missing_dep_rejected() -> None:
    with pytest.raises(ValidationError, match="duplicate"):
        Plan(
            plan_id="p",
            task_id="t",
            goal_refs=["G1"],
            actions=[_read_action("a"), _read_action("a")],
        )
    with pytest.raises(ValidationError, match="unknown"):
        Plan(
            plan_id="p",
            task_id="t",
            goal_refs=["G1"],
            actions=[_read_action("a", ("missing_step",))],
        )


def test_unknown_or_destructive_tool_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown"):
        Action(
            action_id="a1",
            tool="delete_payment",
            kind=ActionKind.WRITE,
            args={"payment_id": "P100"},
        )
    with pytest.raises(ValidationError, match="unknown"):
        Action(
            action_id="a2",
            tool="execute_sql",
            kind=ActionKind.READ,
            args={"sql": "SELECT * FROM orders"},
        )


@pytest.mark.parametrize("bad_amount", [0, -1000, 250_000.0, 250_000.5, True, "250000"])
def test_invalid_integer_vnd_amount_rejected(bad_amount: object) -> None:
    with pytest.raises(ValidationError):
        Action(
            action_id="a1",
            tool="allocate_payment",
            kind=ActionKind.WRITE,
            args={"payment_id": "P100", "order_id": "A101", "amount_vnd": bad_amount},
        )


def test_unknown_order_status_rejected() -> None:
    with pytest.raises(ValidationError):
        Action(
            action_id="a2",
            tool="update_payment_status",
            kind=ActionKind.WRITE,
            args={"order_id": "A101", "status": "SettledElsewhere"},
        )


def test_extra_fields_rejected_on_action_and_plan() -> None:
    with pytest.raises(ValidationError):
        Action(
            action_id="a1",
            tool="search_orders",
            kind=ActionKind.READ,
            extra_injected_field="nope",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        Plan(
            plan_id="p",
            task_id="t",
            goal_refs=["G1"],
            actions=[_alloc_action("a1")],
            llm_override_policy=True,  # type: ignore[call-arg]
        )


def test_content_hash_is_deterministic_and_excludes_revision() -> None:
    p0 = Plan(
        plan_id="plan-1",
        task_id="task-1",
        revision=0,
        goal_refs=["G1"],
        actions=[_alloc_action("a1")],
    )
    p3 = Plan(
        plan_id="plan-1",
        task_id="task-1",
        revision=3,
        goal_refs=["G1"],
        actions=[_alloc_action("a1")],
    )
    assert p0.content_hash() == p3.content_hash()
