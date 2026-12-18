"""EPCR violation localization & coupled component analysis (README §2.3)."""

from __future__ import annotations

from dataclasses import dataclass

from dataguard.core.violation import Violation
from dataguard.simulation.resources import ResourceGraphAnalysis, localize_impacted_actions


@dataclass(frozen=True, slots=True)
class FaultLocalization:
    """Structured localization output isolating faulty and coupled actions."""

    faulty_action_ids: list[str]
    transitive_descendant_ids: list[str]
    coupled_action_ids: list[str]
    impacted_component_ids: list[str]
    independent_safe_component_ids: list[str]
    affected_resource_keys: list[str]
    primary_rule_id: str | None
    primary_magnitude: int | None


def localize_faults(
    graph: ResourceGraphAnalysis,
    violations: list[Violation],
) -> FaultLocalization:
    """Delegate fault localization to BE3 ResourceGraphAnalysis and summarize fault metadata."""
    area = localize_impacted_actions(graph, violations)
    primary = violations[0] if violations else None
    keys: set[str] = set()
    for v in violations:
        keys.update(v.resource_keys)
    return FaultLocalization(
        faulty_action_ids=list(area["faulty_action_ids"]),
        transitive_descendant_ids=list(area["transitive_descendant_ids"]),
        coupled_action_ids=list(area["coupled_action_ids"]),
        impacted_component_ids=list(
            area.get("affected_component_ids", area.get("impacted_component_ids", []))
        ),
        independent_safe_component_ids=list(area["independent_safe_component_ids"]),
        affected_resource_keys=sorted(keys),
        primary_rule_id=primary.rule_id if primary else None,
        primary_magnitude=primary.magnitude if primary else None,
    )


__all__ = ["FaultLocalization", "localize_faults"]
