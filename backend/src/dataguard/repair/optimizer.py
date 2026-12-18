"""Bounded allocation repair over verified edges of the pinned resource graph."""

from collections import defaultdict
from time import monotonic

import z3

from dataguard.core.execution import RepairResult, SolverStatus
from dataguard.core.plan import Action, Plan, PlanEdit
from dataguard.core.violation import EditOp
from dataguard.simulation.resources import localize_impacted_actions


def solve(plan: Plan, graph, scope, policy, violations, context, settings, excluded):
    """Keep hard targets, existing balances, atomic groups and resource coupling intact."""
    start = monotonic()

    def result(status, reason, edits=None, repaired=None):
        return RepairResult(
            status=status,
            reason=reason,
            original_revision=plan.revision,
            repaired_revision=repaired.revision if repaired else None,
            repaired_plan=repaired,
            edits=edits or [],
            elapsed_ms=int((monotonic() - start) * 1000),
            attempts=len(excluded) + 1,
        )

    if not violations or any(not v.repairable for v in violations):
        return result(SolverStatus.SKIPPED, "Non-repairable decision")
    area = localize_impacted_actions(graph, violations)
    touched = set(area["coupled_action_ids"])
    if not touched:
        return result(SolverStatus.SKIPPED, "No scoped component identified")
    opt = z3.Optimize()
    opt.set(timeout=max(1, settings.repair_z3_timeout_ms), priority="lex")
    eligible = set(context.available_evidence_ids)
    allowed_orders = {o["order_id"] for o in context.orders}
    allowed_payments = {p["payment_id"] for p in context.payments}
    possible = defaultdict(list)
    for link in graph.eligible_links:
        if (
            link.order_id in allowed_orders
            and link.payment_id in allowed_payments
            and set(link.evidence_ids) <= eligible
            and link.remaining_bound_vnd > 0
            and not link.existing_allocated_vnd
        ):
            possible[link.order_id].append(link)
    hard = {oid for g in scope.goals if g.required for oid in g.target_entity_ids}
    partial = scope.allow_partial_completion and all(
        g.allow_partial for g in scope.goals if g.required
    )
    keep = {}
    removed = {}
    for i, component in enumerate(graph.components):
        active = z3.Bool(f"component_{i}")
        if (
            not partial
            or not component.independent_from_others
            or not component.order_ids
            or set(component.order_ids) & hard
            or not set(component.action_ids) <= touched
            or not area["independent_safe_component_ids"]
        ):
            opt.add(active)
        for aid in component.action_ids:
            keep[aid] = active
    if set(keep) != {a.action_id for a in plan.actions}:
        return result(SolverStatus.SKIPPED, "Unsupported action footprint")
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
        variables[f"k{i}"] = active
        if a.tool == "update_payment_status" and a.args["status"] == "Paid":
            paid.add(oid)
        if a.tool != "allocate_payment":
            continue
        pid = a.args["payment_id"]
        amount = a.args["amount_vnd"]
        if oid not in allowed_orders or pid not in allowed_payments:
            return result(SolverStatus.SKIPPED, "Allocation outside the scoped read set")
        options = []
        limit = max(1, settings.repair_max_candidates_per_group)
        links = sorted(possible[oid], key=lambda edge: edge.payment_id != pid)[:limit]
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
        # A redundant allocation can be removed only if no action depends on it
        # and the order is still fully covered by another action.
        redundant = (
            aid in touched
            and oid not in hard
            and sum(
                b.tool == "allocate_payment" and b.args["order_id"] == oid for b in plan.actions
            )
            > 1
            and not any(aid in b.depends_on for b in plan.actions)
            and not any(aid in g.action_ids for g in plan.atomic_groups)
        )
        remove = z3.Bool(f"remove_{i}")
        removed[aid] = remove
        if not redundant:
            opt.add(z3.Not(remove))
        opt.add(z3.Implies(remove, active))
        costs.append(z3.If(remove, 1, 0))
        opt.add(
            z3.Sum([z3.If(on, 1, 0) for _, on, _ in options])
            == z3.If(z3.And(active, z3.Not(remove)), 1, 0)
        )
    for flags in pairs.values():
        opt.add(z3.Sum([z3.If(x, 1, 0) for x in flags]) <= 1)
    for pid, amounts in payment_amounts.items():
        opt.add(z3.Sum(amounts) <= graph.payment_balances[pid].available_vnd)
    for a in plan.actions:
        if a.tool != "allocate_payment":
            continue
        oid = a.args["order_id"]
        due = graph.order_outstandings[oid].outstanding_vnd
        total = z3.Sum(order_amounts[oid])
        opt.add(total <= due)
        if oid in paid or oid in hard:
            opt.add(z3.Implies(keep[a.action_id], total == due))
        else:
            opt.add(z3.Implies(keep[a.action_id], total >= min(due, a.args["amount_vnd"])))
        opt.add(z3.Implies(removed[a.action_id], total == due))
    opt.add(
        z3.Sum([v for vs in payment_amounts.values() for v in vs])
        <= policy.budgets.max_gross_allocation_vnd
    )
    count = z3.Sum([z3.If(k, 1, 0) for k in keep.values()])
    opt.add(count > 0, count <= policy.budgets.max_operations)
    for assignment in excluded:
        opt.add(z3.Or([v != assignment[k] for k, v in variables.items()]))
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
    edits = []
    updated = []
    proofs = defaultdict(list)
    dropped = set()
    for a in plan.topological_order():
        aid = a.action_id
        oid = a.args.get("order_id")
        new = a
        if not z3.is_true(model.eval(keep[aid])):
            dropped.add(aid)
            op = EditOp.SPLIT
            new = None
        elif aid in removed and z3.is_true(model.eval(removed[aid])):
            dropped.add(aid)
            op = EditOp.REMOVE
            new = None
        elif aid in choices:
            link, val = next(
                (edge, model.eval(v).as_long())
                for edge, on, v in choices[aid]
                if z3.is_true(model.eval(on))
            )
            proofs[oid].extend(link.evidence_ids)
            op = EditOp.ADJUST if link.payment_id == a.args["payment_id"] else EditOp.REPLACE
            new = Action.model_validate(
                {
                    **a.model_dump(),
                    "args": dict(order_id=oid, payment_id=link.payment_id, amount_vnd=val),
                    "evidence_ids": link.evidence_ids,
                }
            )
        elif a.tool == "update_payment_status" and aid in touched and proofs[oid]:
            new = a.model_copy(update={"evidence_ids": sorted(set(proofs[oid]))})
            op = EditOp.REPLACE
        if new is not None:
            updated.append(new)
        if new != a:
            edits.append(
                PlanEdit(
                    op=op,
                    target_action_id=aid,
                    replacement_actions=[new] if new else [],
                    evidence_ids=new.evidence_ids if new else [],
                    reason="Scoped evidence and pinned balances"
                    if new
                    else "Excluded from approved subset",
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
