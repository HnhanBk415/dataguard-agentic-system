"""Resource footprints, conflict graph, balances, eligible links, and fault localization (BE3)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Literal

from pydantic import Field, StrictInt

from dataguard.core.base import StrictModel
from dataguard.core.contracts import ResourceFootprint
from dataguard.core.evidence import EligibleLink
from dataguard.core.plan import ActionKind, Plan
from dataguard.core.policy_model import EffectivePolicy, TaskScope
from dataguard.core.violation import Violation
from dataguard.db.connection import get_db_identity
from dataguard.simulation.scheduler import infer_mandatory_dependencies
from dataguard.tools.registry import ToolRegistry, get_default_tool_registry
from dataguard.verification.invariants import ELIGIBLE_ALLOCATION_STATUSES

ResourceEdgeKind = Literal[
    "EXPLICIT_DAG",
    "INFERRED_MANDATORY",
    "SHARED_PAYMENT",
    "SHARED_ORDER",
    "SHARED_SOURCE_RECORD",
]


class PaymentBalanceState(StrictModel):
    """Scoped canonical payment balance snapshot exported for EPCR constraint compilation."""

    payment_id: str = Field(min_length=1)
    branch_scope: str = Field(min_length=1)
    effective_status: str = Field(min_length=1)
    amount_vnd: StrictInt = Field(ge=0)
    existing_allocated_vnd: StrictInt = Field(ge=0)
    available_vnd: StrictInt = Field(ge=0)
    currency: str = Field(default="VND", min_length=1)


class OrderOutstandingState(StrictModel):
    """Scoped canonical order payable/outstanding snapshot exported for EPCR."""

    order_id: str = Field(min_length=1)
    branch_id: str = Field(min_length=1)
    payment_status: str = Field(min_length=1)
    payable_vnd: StrictInt = Field(ge=0)
    existing_allocated_vnd: StrictInt = Field(ge=0)
    outstanding_vnd: StrictInt = Field(ge=0)
    open_review_count: StrictInt = Field(ge=0)
    currency: str = Field(default="VND", min_length=1)


class ResourceEdge(StrictModel):
    """Coupling edge between two actions via DAG dependency or shared domain resource."""

    action_a: str = Field(min_length=1)
    action_b: str = Field(min_length=1)
    edge_kind: ResourceEdgeKind
    shared_resources: list[str] = Field(default_factory=list)


class ResourceComponent(StrictModel):
    """Connected component of coupled actions (DAG + shared payment/order/source_record)."""

    component_id: str = Field(min_length=1)
    action_ids: list[str] = Field(default_factory=list)
    payment_ids: list[str] = Field(default_factory=list)
    order_ids: list[str] = Field(default_factory=list)
    record_keys: list[str] = Field(default_factory=list)
    independent_from_others: bool = True


class ResourceGraphAnalysis(StrictModel):
    """Complete scoped resource graph, balances, and eligible links exported to BE4 EPCR."""

    plan_id: str = Field(min_length=1)
    revision: StrictInt = Field(ge=0)
    snapshot_id: str = Field(min_length=1)
    data_version: StrictInt = Field(ge=0)
    footprints: dict[str, ResourceFootprint] = Field(default_factory=dict)
    inferred_dependencies: dict[str, list[str]] = Field(default_factory=dict)
    edges: list[ResourceEdge] = Field(default_factory=list)
    components: list[ResourceComponent] = Field(default_factory=list)
    payment_balances: dict[str, PaymentBalanceState] = Field(default_factory=dict)
    order_outstandings: dict[str, OrderOutstandingState] = Field(default_factory=dict)
    eligible_links: list[EligibleLink] = Field(default_factory=list)
    global_budget_limits: dict[str, int] = Field(default_factory=dict)
    global_budget_coupled: bool = True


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


def _query_payment_balances(
    conn: sqlite3.Connection,
    tenant_id: str,
    branch_ids: list[str],
) -> dict[str, PaymentBalanceState]:
    branches = sorted(set(branch_ids))
    placeholders = ",".join("?" for _ in branches)
    rows = conn.execute(
        f"""
        SELECT p.payment_id, p.branch_scope, p.effective_status, p.amount_vnd, p.currency,
               COALESCE(SUM(CASE WHEN a.status = 'Active' THEN a.amount_vnd ELSE 0 END), 0)
                   AS existing_allocated
        FROM payments p
        LEFT JOIN payment_allocations a
            ON a.payment_id = p.payment_id AND a.tenant_id = p.tenant_id
        WHERE p.tenant_id = ? AND p.branch_scope IN ({placeholders})
        GROUP BY p.payment_id
        ORDER BY p.payment_id ASC
        """,
        [tenant_id, *branches],
    ).fetchall()

    balances: dict[str, PaymentBalanceState] = {}
    for row in rows:
        pid = str(row["payment_id"])
        status = str(row["effective_status"])
        amount = int(row["amount_vnd"])
        existing = int(row["existing_allocated"])
        available = max(0, amount - existing) if status == "Confirmed" else 0
        balances[pid] = PaymentBalanceState(
            payment_id=pid,
            branch_scope=str(row["branch_scope"]),
            effective_status=status,
            amount_vnd=amount,
            existing_allocated_vnd=existing,
            available_vnd=available,
            currency=str(row["currency"]),
        )
    return balances


def _query_order_outstandings(
    conn: sqlite3.Connection,
    tenant_id: str,
    branch_ids: list[str],
    *,
    fixed_branch_by_order: dict[str, str] | None = None,
) -> dict[str, OrderOutstandingState]:
    branches = sorted(set(branch_ids))
    allowed_set = set(branches)
    fixed_in_scope = {
        oid: target_br
        for oid, target_br in (fixed_branch_by_order or {}).items()
        if target_br in allowed_set
    }
    placeholders = ",".join("?" for _ in branches)
    extra_clause = ""
    params: list[Any] = [tenant_id, *branches]
    if fixed_in_scope:
        fixed_ids = sorted(fixed_in_scope.keys())
        fixed_ph = ",".join("?" for _ in fixed_ids)
        extra_clause = (
            f" OR (o.order_id IN ({fixed_ph}) AND o.branch_id IN ('', 'UNASSIGNED'))"
        )
        params.extend(fixed_ids)
    rows = conn.execute(
        f"""
        SELECT o.order_id, o.branch_id, o.payment_status, o.amount_vnd, o.currency,
               COALESCE(SUM(CASE WHEN a.status = 'Active' THEN a.amount_vnd ELSE 0 END), 0)
                   AS existing_allocated,
               (SELECT COUNT(*) FROM review_cases rc
                WHERE rc.tenant_id = o.tenant_id
                  AND rc.order_id = o.order_id
                  AND rc.status = 'Open') AS open_reviews
        FROM orders o
        LEFT JOIN payment_allocations a
            ON a.order_id = o.order_id AND a.tenant_id = o.tenant_id
        WHERE o.tenant_id = ? AND (o.branch_id IN ({placeholders}){extra_clause})
        GROUP BY o.order_id
        ORDER BY o.order_id ASC
        """,
        params,
    ).fetchall()

    outstandings: dict[str, OrderOutstandingState] = {}
    for row in rows:
        oid = str(row["order_id"])
        payable = int(row["amount_vnd"])
        existing = int(row["existing_allocated"])
        eff_branch = fixed_in_scope.get(oid, str(row["branch_id"]))
        outstandings[oid] = OrderOutstandingState(
            order_id=oid,
            branch_id=eff_branch,
            payment_status=str(row["payment_status"]),
            payable_vnd=payable,
            existing_allocated_vnd=existing,
            outstanding_vnd=max(0, payable - existing),
            open_review_count=int(row["open_reviews"]),
            currency=str(row["currency"]),
        )
    return outstandings


def _query_eligible_links(
    conn: sqlite3.Connection,
    tenant_id: str,
    branch_ids: list[str],
    payment_balances: dict[str, PaymentBalanceState],
    order_outstandings: dict[str, OrderOutstandingState],
) -> list[EligibleLink]:
    """Derive evidence-backed eligible (payment_id, order_id) links strictly from SQLite state.

    Never invents payments or relaxes evidence eligibility:
    - Payment must exist in scope and have effective_status == 'Confirmed'.
    - Order must exist in scope and match payment branch & currency ('VND').
    - Evidence must be unrevoked, eligible (VERIFIED_FOR_ALLOCATION or CONFIRMED_MANUAL),
      within scope branches, and allow 'allocation'.
    """
    branch_set = set(branch_ids)
    ev_rows = conn.execute(
        """
        SELECT evidence_id, branch_scope_json, payment_id, order_id,
               amount_bound_vnd, allowed_uses_json, eligibility, revoked
        FROM evidence
        WHERE tenant_id = ?
          AND revoked = 0
          AND payment_id IS NOT NULL
          AND order_id IS NOT NULL
        ORDER BY evidence_id ASC
        """,
        (tenant_id,),
    ).fetchall()

    pair_evidence: dict[tuple[str, str], list[str]] = {}
    pair_caps: dict[tuple[str, str], int] = {}

    for row in ev_rows:
        if str(row["eligibility"]) not in ELIGIBLE_ALLOCATION_STATUSES:
            continue
        try:
            ev_branches = set(json.loads(str(row["branch_scope_json"])))
            allowed_uses = set(json.loads(str(row["allowed_uses_json"])))
        except json.JSONDecodeError:
            continue
        if not ev_branches or not ev_branches.issubset(branch_set):
            continue
        if "allocation" not in allowed_uses:
            continue

        pid = str(row["payment_id"])
        oid = str(row["order_id"])
        p_state = payment_balances.get(pid)
        o_state = order_outstandings.get(oid)
        if p_state is None or o_state is None:
            continue
        if p_state.effective_status != "Confirmed":
            continue
        if p_state.branch_scope != o_state.branch_id:
            continue
        if p_state.currency != "VND" or o_state.currency != "VND":
            continue

        ev_bound = (
            int(row["amount_bound_vnd"])
            if row["amount_bound_vnd"] is not None
            else min(p_state.amount_vnd, o_state.payable_vnd)
        )
        pair = (pid, oid)
        pair_evidence.setdefault(pair, []).append(str(row["evidence_id"]))
        pair_caps[pair] = max(pair_caps.get(pair, 0), ev_bound)

    links: list[EligibleLink] = []
    for pid, oid in sorted(pair_evidence.keys()):
        existing_pair = int(
            conn.execute(
                """
                SELECT COALESCE(SUM(amount_vnd), 0)
                FROM payment_allocations
                WHERE tenant_id = ? AND payment_id = ? AND order_id = ? AND status = 'Active'
                """,
                (tenant_id, pid, oid),
            ).fetchone()[0]
        )
        max_amt = pair_caps[(pid, oid)]
        remaining = max(0, max_amt - existing_pair)
        links.append(
            EligibleLink(
                payment_id=pid,
                order_id=oid,
                branch_id=order_outstandings[oid].branch_id,
                evidence_ids=sorted(set(pair_evidence[(pid, oid)])),
                max_amount_vnd=max_amt,
                existing_allocated_vnd=existing_pair,
                remaining_bound_vnd=remaining,
            )
        )
    return links


def _build_resource_edges_and_components(
    plan: Plan,
    footprints: dict[str, ResourceFootprint],
    inferred_deps: dict[str, list[str]],
) -> tuple[list[ResourceEdge], list[ResourceComponent]]:
    write_ids = sorted(footprints.keys())
    write_set = set(write_ids)
    edges: list[ResourceEdge] = []

    # 1. Explicit DAG edges
    for action in plan.actions:
        if action.action_id not in write_set:
            continue
        for dep in sorted(action.depends_on):
            if dep in write_set:
                edges.append(
                    ResourceEdge(
                        action_a=dep,
                        action_b=action.action_id,
                        edge_kind="EXPLICIT_DAG",
                        shared_resources=[],
                    )
                )

    # 2. Inferred mandatory edges
    for aid, deps in sorted(inferred_deps.items()):
        if aid not in write_set:
            continue
        for dep in sorted(deps):
            if dep in write_set:
                edges.append(
                    ResourceEdge(
                        action_a=dep,
                        action_b=aid,
                        edge_kind="INFERRED_MANDATORY",
                        shared_resources=[],
                    )
                )

    # 3. Shared resource conflict edges (even without DAG edges)
    for aid_a, aid_b, shared in find_resource_conflicts(footprints):
        payments = [k for k in shared if k.startswith("payment:")]
        orders = [k for k in shared if k.startswith("order:")]
        sources = [k for k in shared if k.startswith("source_record:")]
        if payments:
            edges.append(
                ResourceEdge(
                    action_a=aid_a,
                    action_b=aid_b,
                    edge_kind="SHARED_PAYMENT",
                    shared_resources=payments,
                )
            )
        if orders:
            edges.append(
                ResourceEdge(
                    action_a=aid_a,
                    action_b=aid_b,
                    edge_kind="SHARED_ORDER",
                    shared_resources=orders,
                )
            )
        if sources:
            edges.append(
                ResourceEdge(
                    action_a=aid_a,
                    action_b=aid_b,
                    edge_kind="SHARED_SOURCE_RECORD",
                    shared_resources=sources,
                )
            )

    # 4. Connected components via union-find over all coupling edges
    parent: dict[str, str] = {aid: aid for aid in write_ids}

    def _find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(x: str, y: str) -> None:
        rx, ry = _find(x), _find(y)
        if rx != ry:
            if rx < ry:
                parent[ry] = rx
            else:
                parent[rx] = ry

    for edge in edges:
        _union(edge.action_a, edge.action_b)

    groups: dict[str, list[str]] = {}
    for aid in write_ids:
        groups.setdefault(_find(aid), []).append(aid)

    components: list[ResourceComponent] = []
    sorted_groups = sorted(groups.items(), key=lambda kv: kv[1][0])
    for idx, (_root, members) in enumerate(sorted_groups, start=1):
        sorted_members = sorted(members)
        comp_payments = sorted({pid for m in sorted_members for pid in footprints[m].payment_ids})
        comp_orders = sorted({oid for m in sorted_members for oid in footprints[m].order_ids})
        comp_keys = sorted({rk for m in sorted_members for rk in footprints[m].record_keys})
        components.append(
            ResourceComponent(
                component_id=f"COMP-{idx:02d}",
                action_ids=sorted_members,
                payment_ids=comp_payments,
                order_ids=comp_orders,
                record_keys=comp_keys,
                independent_from_others=True,
            )
        )

    return edges, components


def analyze_plan_resources(
    conn: sqlite3.Connection,
    plan: Plan,
    policy: EffectivePolicy,
    scope: TaskScope,
    *,
    registry: ToolRegistry | None = None,
    snapshot_id: str | None = None,
) -> ResourceGraphAnalysis:
    """Export actual scoped resource graph, balances, outstanding, and eligible links for EPCR."""
    active_registry = registry or get_default_tool_registry()
    identity = get_db_identity(conn)
    data_version = int(identity.get("data_version", 0))
    resolved_snap = snapshot_id or (
        f"snap-{identity.get('db_id', 'unknown')}-v{data_version}"
        f"-{identity.get('schema_version', 'none')}"
    )

    footprints = compute_plan_footprints(plan, active_registry)
    inferred = infer_mandatory_dependencies(plan)
    edges, components = _build_resource_edges_and_components(plan, footprints, inferred)
    fixed_branch_by_order = {
        str(a.args["order_id"]): str(a.args["branch_id"])
        for a in plan.actions
        if a.tool == "fix_branch"
    }
    payment_balances = _query_payment_balances(conn, scope.tenant_id, scope.branch_ids)
    order_outstandings = _query_order_outstandings(
        conn,
        scope.tenant_id,
        scope.branch_ids,
        fixed_branch_by_order=fixed_branch_by_order,
    )
    eligible_links = _query_eligible_links(
        conn, scope.tenant_id, scope.branch_ids, payment_balances, order_outstandings
    )

    budget_limits = {
        "max_affected_records": int(policy.budgets.max_affected_records),
        "max_gross_allocation_vnd": int(policy.budgets.max_gross_allocation_vnd),
        "max_operations": int(policy.budgets.max_operations),
    }

    return ResourceGraphAnalysis(
        plan_id=plan.plan_id,
        revision=plan.revision,
        snapshot_id=resolved_snap,
        data_version=data_version,
        footprints=footprints,
        inferred_dependencies=inferred,
        edges=edges,
        components=components,
        payment_balances=payment_balances,
        order_outstandings=order_outstandings,
        eligible_links=eligible_links,
        global_budget_limits=budget_limits,
        global_budget_coupled=len(components) > 1,
    )


def localize_impacted_actions(
    analysis: ResourceGraphAnalysis,
    violations: list[Violation],
) -> dict[str, Any]:
    """Localize faulty actions, transitive DAG descendants, and coupled vs independent components.

    Used by BE4 EPCR to determine which actions must be repaired together and which
    components are safely separable under SPLIT.
    """
    faulty: set[str] = set()
    violated_keys: set[str] = set()

    for v in violations:
        if v.action_id and v.action_id in analysis.footprints:
            faulty.add(v.action_id)
        violated_keys.update(v.resource_keys)

    for aid, fp in analysis.footprints.items():
        if set(fp.record_keys) & violated_keys:
            faulty.add(aid)

    # Directed adjacency from explicit + inferred edges for transitive descendant closure
    children: dict[str, set[str]] = {aid: set() for aid in analysis.footprints}
    for edge in analysis.edges:
        if edge.edge_kind in ("EXPLICIT_DAG", "INFERRED_MANDATORY"):
            children.setdefault(edge.action_a, set()).add(edge.action_b)

    descendants: set[str] = set()
    stack = list(faulty)
    visited = set(faulty)
    while stack:
        curr = stack.pop()
        for nxt in children.get(curr, set()):
            if nxt not in visited:
                visited.add(nxt)
                descendants.add(nxt)
                stack.append(nxt)

    impacted = faulty | descendants
    coupled_component_ids: list[str] = []
    coupled_action_ids: set[str] = set()
    independent_safe_component_ids: list[str] = []

    for comp in analysis.components:
        comp_set = set(comp.action_ids)
        if comp_set & impacted:
            coupled_component_ids.append(comp.component_id)
            coupled_action_ids.update(comp_set)
        else:
            independent_safe_component_ids.append(comp.component_id)

    return {
        "faulty_action_ids": sorted(faulty),
        "transitive_descendant_ids": sorted(descendants),
        "coupled_component_ids": sorted(coupled_component_ids),
        "coupled_action_ids": sorted(coupled_action_ids),
        "independent_safe_component_ids": sorted(independent_safe_component_ids),
    }


__all__ = [
    "OrderOutstandingState",
    "PaymentBalanceState",
    "ResourceComponent",
    "ResourceEdge",
    "ResourceEdgeKind",
    "ResourceGraphAnalysis",
    "analyze_plan_resources",
    "collect_affected_resource_keys",
    "compute_plan_footprints",
    "find_resource_conflicts",
    "localize_impacted_actions",
]
