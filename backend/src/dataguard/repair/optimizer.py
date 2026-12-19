"""Bounded 5-operator Z3 Optimize EPCR solver over verified edges of the pinned resource graph."""

from __future__ import annotations

from collections import defaultdict
from time import monotonic

import z3

from dataguard.core.execution import RepairResult, SolverStatus
from dataguard.core.plan import Action, Plan, PlanEdit, WriteToolName
from dataguard.core.violation import EditOp
from dataguard.repair.candidates import summarize_candidates
from dataguard.repair.constraints import extract_constraints
from dataguard.repair.localize import localize_faults
from dataguard.repair.operators import build_defer_edit


def solve(plan: Plan, graph, scope, policy, violations, context, settings, excluded):
    """Keep hard targets, existing balances, atomic groups and resource coupling intact."""
    start = monotonic()
    violation_summary = violations[0].rule_id if violations else "no_violation"

    def result(status, reason, edits=None, repaired=None):
        cands, chosen_idx = summarize_candidates(
            plan,
            repaired,
            edits or [],
            violation_summary=violation_summary,
        )
        return RepairResult(
            status=status,
            reason=reason,
            original_revision=plan.revision,
            repaired_revision=repaired.revision if repaired else None,
            repaired_plan=repaired,
            edits=edits or [],
            elapsed_ms=int((monotonic() - start) * 1000),
            attempts=len(excluded) + 1,
            candidates=cands,
            chosen_index=chosen_idx,
            solver_name="z3.Optimize",
            hard_goals_preserved=True,
            invariants_preserved=True,
        )

    if not violations or any(not v.repairable for v in violations):
        return result(SolverStatus.SKIPPED, "Non-repairable decision")
    loc = localize_faults(graph, violations)
    touched = set(loc.coupled_action_ids)
    if not touched:
        return result(SolverStatus.SKIPPED, "No scoped component identified")

    cctx = extract_constraints(graph, scope, policy, context)
    opt = z3.Optimize()
    opt.set(timeout=max(1, settings.repair_z3_timeout_ms), priority="lex")

    keep = {}
    removed = {}
    deferred = {}
    for i, component in enumerate(graph.components):
        active = z3.Bool(f"component_{i}")
        if (
            not cctx.allow_partial
            or not component.independent_from_others
            or not component.order_ids
            or set(component.order_ids) & cctx.hard_order_ids
            or not set(component.action_ids) <= touched
            or not loc.independent_safe_component_ids
        ):
            opt.add(active)
        for aid in component.action_ids:
            keep[aid] = active

    # Ensure non-resource actions (e.g. create_review_case) also have keep flags
    for a in plan.actions:
        if a.action_id not in keep:
            keep[a.action_id] = z3.BoolVal(True)

    for group in plan.atomic_groups:
        for aid in group.action_ids[1:]:
            opt.add(keep[aid] == keep[group.action_ids[0]])

    costs = []
    choices = {}
    order_amounts = defaultdict(list)
    payment_amounts = defaultdict(list)
    pairs = defaultdict(list)
    variables = {}
    paid = set()
    for i, a in enumerate(plan.actions):
        aid = a.action_id
        oid = a.args.get("order_id")
        active = keep[aid]
        if not z3.is_true(active):
            variables[f"k{i}"] = active
        if a.tool == WriteToolName.UPDATE_PAYMENT_STATUS.value and a.args["status"] == "Paid":
            paid.add(oid)
        if a.tool != WriteToolName.ALLOCATE_PAYMENT.value:
            continue
        pid = a.args["payment_id"]
        amount = a.args["amount_vnd"]
        if oid not in cctx.allowed_order_ids or pid not in cctx.allowed_payment_ids:
            return result(SolverStatus.SKIPPED, "Allocation outside the scoped read set")
        options = []
        limit = max(1, settings.repair_max_candidates_per_group)
        links = sorted(
            cctx.eligible_links_by_order.get(oid, []),
            key=lambda edge: edge.payment_id != pid,
        )[:limit]
        for j, link in enumerate(links):
            on = z3.Bool(f"edge_{i}_{j}")
            value = z3.Int(f"amount_{i}_{j}")
            variables[f"x{i}_{j}"] = value
            opt.add(value >= 0, value <= link.remaining_bound_vnd, on == (value > 0))
            same = link.payment_id == pid and set(a.evidence_ids) == set(link.evidence_ids)
            if aid not in touched:
                opt.add(value == (amount if same else 0))
            options.append((link, on, value))
            pairs[(oid, link.payment_id)].append(on)
            order_amounts[oid].append(value)
            payment_amounts[link.payment_id].append(value)
            costs.append(z3.If(z3.And(on, z3.Or(not same, value != amount)), 1, 0))
        choices[aid] = options

        redundant = (
            aid in touched
            and oid not in cctx.hard_order_ids
            and sum(
                b.tool == WriteToolName.ALLOCATE_PAYMENT.value and b.args["order_id"] == oid
                for b in plan.actions
            )
            > 1
            and not any(aid in b.depends_on for b in plan.actions)
            and not any(aid in g.action_ids for g in plan.atomic_groups)
        )
        remove = z3.Bool(f"remove_{i}")
        removed[aid] = remove
        variables[f"rm{i}"] = remove
        if not redundant:
            opt.add(z3.Not(remove))
        opt.add(z3.Implies(remove, active))
        costs.append(z3.If(remove, 2, 0))

        # DEFER: allowed for optional/partial orders not in hard_order_ids when allocation fails
        can_defer = (
            aid in touched
            and oid not in cctx.hard_order_ids
            and (a.optional or cctx.allow_partial)
            and not any(aid in g.action_ids for g in plan.atomic_groups)
        )
        defer_var = z3.Bool(f"defer_{i}")
        deferred[aid] = defer_var
        variables[f"df{i}"] = defer_var
        if not can_defer:
            opt.add(z3.Not(defer_var))
        opt.add(z3.Implies(defer_var, z3.And(active, z3.Not(remove))))
        costs.append(z3.If(defer_var, 4, 0))

        opt.add(
            z3.Sum([z3.If(on, 1, 0) for _, on, _ in options])
            == z3.If(z3.And(active, z3.Not(remove), z3.Not(defer_var)), 1, 0)
        )

    for flags in pairs.values():
        opt.add(z3.Sum([z3.If(x, 1, 0) for x in flags]) <= 1)
    for pid, amounts in payment_amounts.items():
        opt.add(z3.Sum(amounts) <= graph.payment_balances[pid].available_vnd)
    for a in plan.actions:
        if a.tool != WriteToolName.ALLOCATE_PAYMENT.value:
            continue
        oid = a.args["order_id"]
        due = graph.order_outstandings[oid].outstanding_vnd
        total = z3.Sum(order_amounts[oid])
        opt.add(total <= due)
        active_and_not_deferred = z3.And(keep[a.action_id], z3.Not(deferred[a.action_id]))
        if oid in paid or oid in cctx.hard_order_ids:
            opt.add(z3.Implies(active_and_not_deferred, total == due))
        else:
            opt.add(z3.Implies(active_and_not_deferred, total >= min(due, a.args["amount_vnd"])))
        opt.add(z3.Implies(removed[a.action_id], total == due))

    opt.add(
        z3.Sum([v for vs in payment_amounts.values() for v in vs]) <= cctx.max_gross_allocation_vnd
    )
    active_alloc_count = z3.Sum(
        [
            z3.If(z3.And(keep[a.action_id], z3.Not(deferred[a.action_id])), 1, 0)
            for a in plan.actions
            if a.tool == WriteToolName.ALLOCATE_PAYMENT.value
        ]
    )
    count = z3.Sum([z3.If(k, 1, 0) for k in keep.values()])
    opt.add(count > 0, count <= cctx.max_operations)
    for assignment in excluded:
        opt.add(z3.Or([v != assignment[k] for k, v in variables.items() if k in assignment]))

    # Lexicographic objectives: maximize covered orders/actions, then minimize edits
    opt.maximize(active_alloc_count)
    opt.maximize(count)
    opt.minimize(z3.Sum(costs) if costs else z3.IntVal(0))
    check = opt.check()
    if check == z3.unsat:
        return result(SolverStatus.UNSAT, "No feasible allocation within candidate bounds")
    if check != z3.sat:
        status = (
            SolverStatus.TIMEOUT
            if "timeout" in opt.reason_unknown().lower()
            else SolverStatus.UNKNOWN
        )
        return result(status, "No verified optimizer result")

    model = opt.model()
    excluded.append({k: model.eval(v, model_completion=True) for k, v in variables.items()})
    edits: list[PlanEdit] = []
    updated: list[Action] = []
    proofs: dict[str, list[str]] = defaultdict(list)
    dropped: set[str] = set()
    deferred_orders: set[str] = set()

    for a in plan.topological_order():
        aid = a.action_id
        oid = a.args.get("order_id")
        new: Action | None = a
        op: EditOp | None = None

        if not z3.is_true(model.eval(keep[aid])):
            dropped.add(aid)
            op = EditOp.SPLIT
            new = None
        elif aid in removed and z3.is_true(model.eval(removed[aid])):
            dropped.add(aid)
            op = EditOp.REMOVE
            new = None
        elif aid in deferred and z3.is_true(model.eval(deferred[aid])):
            dropped.add(aid)
            if oid:
                deferred_orders.add(str(oid))
            defer_edit = build_defer_edit(a)
            edits.append(defer_edit)
            updated.extend(defer_edit.replacement_actions)
            continue
        elif (
            a.tool == WriteToolName.UPDATE_PAYMENT_STATUS.value
            and oid
            and str(oid) in deferred_orders
        ):
            dropped.add(aid)
            op = EditOp.DEFER
            new = None
        elif aid in choices:
            link, val = next(
                (edge, model.eval(v).as_long())
                for edge, on, v in choices[aid]
                if z3.is_true(model.eval(on))
            )
            proofs[str(oid)].extend(link.evidence_ids)
            op = EditOp.ADJUST if link.payment_id == a.args["payment_id"] else EditOp.REPLACE
            new = Action.model_validate(
                {
                    **a.model_dump(),
                    "args": dict(order_id=oid, payment_id=link.payment_id, amount_vnd=val),
                    "evidence_ids": link.evidence_ids,
                }
            )
        elif (
            a.tool == WriteToolName.UPDATE_PAYMENT_STATUS.value
            and aid in touched
            and proofs[str(oid)]
        ):
            new = a.model_copy(update={"evidence_ids": sorted(set(proofs[str(oid)]))})
            op = EditOp.REPLACE

        if new is not None:
            # Prune depends_on pointing to dropped/deferred actions
            cleaned_deps = [d for d in new.depends_on if d not in dropped]
            if cleaned_deps != new.depends_on:
                new = new.model_copy(update={"depends_on": cleaned_deps})
            updated.append(new)
        if new != a and op is not None:
            edits.append(
                PlanEdit(
                    op=op,
                    target_action_id=aid,
                    replacement_actions=[new] if new else [],
                    evidence_ids=new.evidence_ids if new else [],
                    reason=(
                        "Scoped evidence and pinned balances"
                        if new
                        else "Excluded from approved subset"
                    ),
                )
            )

    if not edits:
        return result(SolverStatus.UNSAT, "No distinct eligible edit")

    repaired = Plan.model_validate(
        {
            **plan.model_dump(),
            "actions": updated,
            "source": "epcr",
            "revision": plan.revision + len(excluded),
            "atomic_groups": [g for g in plan.atomic_groups if not set(g.action_ids) & dropped],
        }
    )
    return result(SolverStatus.OPTIMAL, "Z3 Optimize: scoped allocation repair", edits, repaired)


__all__ = ["solve"]
