"""Deterministic DAG scheduler with mandatory domain dependency inference (BE3)."""

from __future__ import annotations

from dataclasses import dataclass

from dataguard.core.plan import Action, ActionKind, Plan, WriteToolName


class CyclicDependencyError(ValueError):
    """Raised when explicit + inferred dependencies form a cycle."""


@dataclass(frozen=True, slots=True)
class ScheduledPlan:
    """Deterministic serial execution order plus explicit and inferred dependency maps."""

    ordered_actions: list[Action]
    inferred_dependencies: dict[str, list[str]]
    effective_dependencies: dict[str, list[str]]


def infer_mandatory_dependencies(plan: Plan) -> dict[str, list[str]]:
    """Infer domain-mandatory ordering edges not explicitly listed in `depends_on`.

    Rules:
    - Any `allocate_payment` on `order_id` must execute before `update_payment_status`
      on the same `order_id`.
    - Any `link_source_record` on `payment_id` must execute before `allocate_payment`
      on the same `payment_id`.
    """
    allocs_by_order: dict[str, list[str]] = {}
    links_by_payment: dict[str, list[str]] = {}
    fixes_by_order: dict[str, list[str]] = {}

    for action in plan.actions:
        if action.kind != ActionKind.WRITE:
            continue
        if action.tool == WriteToolName.ALLOCATE_PAYMENT.value:
            oid = str(action.args["order_id"])
            allocs_by_order.setdefault(oid, []).append(action.action_id)
        elif action.tool == WriteToolName.LINK_SOURCE_RECORD.value:
            pid = str(action.args["payment_id"])
            links_by_payment.setdefault(pid, []).append(action.action_id)
        elif action.tool == WriteToolName.FIX_BRANCH.value:
            oid = str(action.args["order_id"])
            fixes_by_order.setdefault(oid, []).append(action.action_id)

    inferred: dict[str, list[str]] = {a.action_id: [] for a in plan.actions}
    for action in plan.actions:
        if action.kind != ActionKind.WRITE:
            continue
        extra: set[str] = set()
        if action.tool == WriteToolName.UPDATE_PAYMENT_STATUS.value:
            oid = str(action.args["order_id"])
            extra.update(allocs_by_order.get(oid, []))
        elif action.tool == WriteToolName.ALLOCATE_PAYMENT.value:
            pid = str(action.args["payment_id"])
            oid = str(action.args["order_id"])
            extra.update(links_by_payment.get(pid, []))
            extra.update(fixes_by_order.get(oid, []))
        extra.discard(action.action_id)
        # Only list dependencies that are genuinely inferred (not already explicit)
        new_deps = sorted(extra - set(action.depends_on))
        inferred[action.action_id] = new_deps

    return inferred


def schedule_plan(plan: Plan) -> ScheduledPlan:
    """Return a deterministic serial topological schedule over explicit + inferred edges."""
    by_id = {a.action_id: a for a in plan.actions}
    inferred = infer_mandatory_dependencies(plan)
    effective: dict[str, list[str]] = {}
    indeg: dict[str, int] = {}
    children: dict[str, list[str]] = {a.action_id: [] for a in plan.actions}

    for action in plan.actions:
        merged = sorted(set(action.depends_on) | set(inferred[action.action_id]))
        effective[action.action_id] = merged
        indeg[action.action_id] = len(merged)
        for dep in merged:
            children[dep].append(action.action_id)

    ready = sorted(aid for aid, degree in indeg.items() if degree == 0)
    ordered: list[Action] = []
    while ready:
        current = ready.pop(0)
        ordered.append(by_id[current])
        for nxt in children[current]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt)
        ready.sort()

    if len(ordered) != len(plan.actions):
        raise CyclicDependencyError(
            "Plan contains a dependency cycle after mandatory domain dependency inference."
        )

    return ScheduledPlan(
        ordered_actions=ordered,
        inferred_dependencies=inferred,
        effective_dependencies=effective,
    )


__all__ = [
    "CyclicDependencyError",
    "ScheduledPlan",
    "infer_mandatory_dependencies",
    "schedule_plan",
]
