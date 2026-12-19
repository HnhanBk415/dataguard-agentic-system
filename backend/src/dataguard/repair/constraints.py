"""EPCR constraint extraction from pinned ResourceGraphAnalysis, Policy, and TaskScope."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from dataguard.core.evidence import EligibleLink
from dataguard.core.policy_model import EffectivePolicy, TaskScope
from dataguard.simulation.resources import ResourceGraphAnalysis


@dataclass(frozen=True, slots=True)
class RepairConstraintContext:
    """Immutable constraint data compiled before calling Z3 Optimize."""

    hard_order_ids: frozenset[str]
    allow_partial: bool
    eligible_links_by_order: dict[str, list[EligibleLink]]
    allowed_order_ids: frozenset[str]
    allowed_payment_ids: frozenset[str]
    max_gross_allocation_vnd: int
    max_operations: int


def extract_constraints(
    graph: ResourceGraphAnalysis,
    scope: TaskScope,
    policy: EffectivePolicy,
    context: object,
) -> RepairConstraintContext:
    """Compile scoped eligible links, hard targets, and cumulative policy limits."""
    eligible_ev = set(getattr(context, "available_evidence_ids", []))
    allowed_orders = frozenset(o["order_id"] for o in getattr(context, "orders", []))
    allowed_payments = frozenset(p["payment_id"] for p in getattr(context, "payments", []))
    possible: dict[str, list[EligibleLink]] = defaultdict(list)
    for link in graph.eligible_links:
        if (
            link.order_id in allowed_orders
            and link.payment_id in allowed_payments
            and set(link.evidence_ids) <= eligible_ev
            and link.remaining_bound_vnd > 0
            and not link.existing_allocated_vnd
        ):
            possible[link.order_id].append(link)

    hard = frozenset(oid for g in scope.goals if g.required for oid in g.target_entity_ids)
    partial = scope.allow_partial_completion and all(
        g.allow_partial for g in scope.goals if g.required
    )
    return RepairConstraintContext(
        hard_order_ids=hard,
        allow_partial=partial,
        eligible_links_by_order=dict(possible),
        allowed_order_ids=allowed_orders,
        allowed_payment_ids=allowed_payments,
        max_gross_allocation_vnd=policy.budgets.max_gross_allocation_vnd,
        max_operations=policy.budgets.max_operations,
    )


__all__ = ["RepairConstraintContext", "extract_constraints"]
