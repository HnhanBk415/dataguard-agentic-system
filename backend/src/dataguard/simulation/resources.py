"""Resource footprints and cross-action resource conflict detection (BE3)."""

from __future__ import annotations

from dataguard.core.contracts import ResourceFootprint
from dataguard.core.plan import ActionKind, Plan
from dataguard.tools.registry import ToolRegistry


def compute_plan_footprints(
    plan: Plan,
    registry: ToolRegistry,
) -> dict[str, ResourceFootprint]:
    """Compute a ResourceFootprint for every write action in a Plan."""
    footprints: dict[str, ResourceFootprint] = {}
    for action in plan.actions:
        if action.kind == ActionKind.WRITE:
            footprints[action.action_id] = registry.compute_footprint(action)
    return footprints


def collect_affected_resource_keys(footprints: dict[str, ResourceFootprint]) -> set[str]:
    """Return the union of all domain record keys touched by write actions."""
    affected: set[str] = set()
    for fp in footprints.values():
        affected.update(fp.record_keys)
    return affected


def find_resource_conflicts(
    footprints: dict[str, ResourceFootprint],
) -> list[tuple[str, str, list[str]]]:
    """Identify pairs of actions sharing a payment, order, or source_record key.

    Conflicts are detected even when no explicit DAG edge connects the two actions
    (e.g., two allocations drawing from the same canonical payment P100).
    """
    action_ids = sorted(footprints.keys())
    conflicts: list[tuple[str, str, list[str]]] = []
    for i, aid_a in enumerate(action_ids):
        keys_a = set(footprints[aid_a].record_keys)
        for aid_b in action_ids[i + 1 :]:
            shared = sorted(keys_a & set(footprints[aid_b].record_keys))
            if shared:
                conflicts.append((aid_a, aid_b, shared))
    return conflicts


__all__ = [
    "collect_affected_resource_keys",
    "compute_plan_footprints",
    "find_resource_conflicts",
]
