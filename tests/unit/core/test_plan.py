import pytest

from dataguard.core import Action, ActionKind, Plan


def _a(id, deps=()):
    return Action(id=id, tool="t", kind=ActionKind.READ, depends_on=list(deps))


def test_topological_order():
    plan = Plan(plan_id="p", task_id="t", goal="g", actions=[_a("b", ["a"]), _a("a")])
    assert [a.id for a in plan.topological_order()] == ["a", "b"]


def test_cycle_rejected():
    with pytest.raises(ValueError):
        Plan(plan_id="p", task_id="t", goal="g", actions=[_a("a", ["b"]), _a("b", ["a"])])
