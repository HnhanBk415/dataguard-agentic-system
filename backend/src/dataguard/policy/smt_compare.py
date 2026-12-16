"""Real Z3 SMT non-escalation verifier and counterexample extractor for EffectivePolicy (BE-10A)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import z3

from dataguard.core.contracts import TOOL_CATALOGUE
from dataguard.core.policy_model import (
    ArgConstraint,
    ArgOp,
    Effect,
    EffectivePolicy,
    PolicyRule,
    SmtComparisonResult,
    SmtStatus,
)
from dataguard.policy.dsl import is_strict_int

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_OTHER_TOOL = "__OTHER_TOOL__"
_OTHER_BRANCH = "__OTHER_BRANCH__"
_OTHER_STR = "__OTHER_STR__"
_UNRESTRICTED_SENTINEL = "__UNRESTRICTED__"


def _dt_to_us(dt: datetime) -> int:
    utc_dt = dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return (utc_dt - _EPOCH_UTC) // timedelta(microseconds=1)


def _us_to_iso(us: int) -> str:
    return (_EPOCH_UTC + timedelta(microseconds=us)).isoformat()


@dataclass
class _ArgSpec:
    kind: str  # "int" | "bool" | "str" | "presence_only"
    str_values: list[str]
    present_sym: z3.BoolRef
    val_sym: Any | None


@dataclass
class _SmtSymbols:
    tool_entries: list[tuple[str, str]]
    pair_sym: z3.ArithRef
    branches: list[str]
    branch_sym: z3.ArithRef
    ts_sym: z3.ArithRef
    has_evidence_sym: z3.BoolRef
    has_approval_sym: z3.BoolRef
    args: dict[str, _ArgSpec]
    regex_syms: dict[tuple[str, str, str, str], z3.BoolRef]
    tables: list[str]
    tbl_sym: z3.ArithRef
    field_pairs: list[tuple[str, str]]
    field_sym: z3.ArithRef
    bud_records: z3.ArithRef
    bud_amount: z3.ArithRef
    bud_ops: z3.ArithRef


def _regex_signature(policy: EffectivePolicy) -> set[tuple[str, str, str, str, str]]:
    sigs: set[tuple[str, str, str, str, str]] = set()
    for rule in policy.rules:
        for c in rule.arg_constraints:
            if c.op == ArgOp.REGEX:
                sigs.add((rule.tool, rule.kind, rule.effect.value, c.arg, str(c.value)))
    return sigs


def _collect_arg_specs(
    parent: EffectivePolicy,
    child: EffectivePolicy,
) -> tuple[bool, str | None, dict[str, tuple[str, list[str]]]]:
    raw_by_arg: dict[str, list[ArgConstraint]] = {}
    for policy in (parent, child):
        for rule in policy.rules:
            for c in rule.arg_constraints:
                raw_by_arg.setdefault(c.arg, []).append(c)

    specs: dict[str, tuple[str, list[str]]] = {}
    for arg_name in sorted(raw_by_arg):
        constraints = raw_by_arg[arg_name]
        saw_int = False
        saw_bool = False
        saw_str = False
        str_constants: set[str] = set()

        for c in constraints:
            if c.op == ArgOp.REGEX:
                continue
            if c.op in (ArgOp.LT, ArgOp.LE, ArgOp.GT, ArgOp.GE):
                if not is_strict_int(c.value):
                    return False, f"Numeric ordering op '{c.op.value}' on '{arg_name}' non-int.", {}
                saw_int = True
                continue

            items = c.value if c.op in (ArgOp.IN, ArgOp.NOT_IN) else [c.value]
            if not isinstance(items, list) or not items:
                return False, f"Unsupported constraint value on '{arg_name}'.", {}
            for item in items:
                if isinstance(item, bool):
                    saw_bool = True
                elif is_strict_int(item):
                    saw_int = True
                elif isinstance(item, str):
                    saw_str = True
                    str_constants.add(item)
                else:
                    return (
                        False,
                        f"Unsupported primitive '{type(item).__name__}' on '{arg_name}'.",
                        {},
                    )

        type_count = int(saw_int) + int(saw_bool) + int(saw_str)
        if type_count > 1:
            return (
                False,
                f"Mixed value types across constraints for argument '{arg_name}'.",
                {},
            )
        if saw_int:
            specs[arg_name] = ("int", [])
        elif saw_bool:
            specs[arg_name] = ("bool", [])
        elif saw_str:
            specs[arg_name] = ("str", sorted(str_constants) + [_OTHER_STR])
        else:
            specs[arg_name] = ("presence_only", [])

    return True, None, specs


def _build_symbols(
    solver: z3.Solver,
    parent: EffectivePolicy,
    child: EffectivePolicy,
    raw_arg_specs: dict[str, tuple[str, list[str]]],
) -> _SmtSymbols:
    tool_set: set[tuple[str, str]] = {
        (name, contract.kind.value) for name, contract in TOOL_CATALOGUE.items()
    }
    for policy in (parent, child):
        for rule in policy.rules:
            tool_set.add((rule.tool, rule.kind))
    tool_set.add((_OTHER_TOOL, "read"))
    tool_set.add((_OTHER_TOOL, "write"))
    tool_entries = sorted(tool_set)
    pair_sym = z3.Int("req_tool_pair_idx")
    solver.add(pair_sym >= 0, pair_sym < len(tool_entries))

    branch_set = set(parent.branch_ids) | set(child.branch_ids)
    for policy in (parent, child):
        for rule in policy.rules:
            if rule.branches is not None:
                branch_set.update(rule.branches)
    branches = sorted(branch_set) + [_OTHER_BRANCH]
    branch_sym = z3.Int("req_branch_idx")
    solver.add(branch_sym >= 0, branch_sym < len(branches))

    ts_sym = z3.Int("req_timestamp_us")
    has_evidence_sym = z3.Bool("req_has_evidence")
    has_approval_sym = z3.Bool("req_has_approval")

    args: dict[str, _ArgSpec] = {}
    regex_syms: dict[tuple[str, str, str, str], z3.BoolRef] = {}
    for arg_name, (kind, str_vals) in raw_arg_specs.items():
        present_sym = z3.Bool(f"present_{arg_name}")
        val_sym: Any = None
        if kind == "int":
            val_sym = z3.Int(f"val_int_{arg_name}")
        elif kind == "bool":
            val_sym = z3.Bool(f"val_bool_{arg_name}")
        elif kind == "str":
            val_sym = z3.Int(f"val_str_{arg_name}")
            solver.add(val_sym >= 0, val_sym < len(str_vals))
        args[arg_name] = _ArgSpec(
            kind=kind,
            str_values=str_vals,
            present_sym=present_sym,
            val_sym=val_sym,
        )

    for policy in (parent, child):
        for rule in policy.rules:
            for c in rule.arg_constraints:
                if c.op == ArgOp.REGEX:
                    rkey = (rule.tool, rule.kind, c.arg, str(c.value))
                    if rkey not in regex_syms:
                        regex_syms[rkey] = z3.Bool(
                            f"regex_{len(regex_syms)}_{rule.tool}_{c.arg}"
                        )

    table_set = set(parent.protected_tables) | set(child.protected_tables)
    table_set |= set(parent.allowed_fields.keys()) | set(child.allowed_fields.keys())
    tables = sorted(table_set) + ["__OTHER_TABLE__"]
    tbl_sym = z3.Int("esc_table_idx")
    solver.add(tbl_sym >= 0, tbl_sym < len(tables))

    pair_set: set[tuple[str, str]] = set()
    for policy in (parent, child):
        for tbl, cols in policy.allowed_fields.items():
            for col in cols:
                pair_set.add((tbl, col))
            pair_set.add((tbl, _UNRESTRICTED_SENTINEL))
    pair_set.add(("__OTHER_TABLE__", _UNRESTRICTED_SENTINEL))
    field_pairs = sorted(pair_set)
    field_sym = z3.Int("esc_field_pair_idx")
    solver.add(field_sym >= 0, field_sym < len(field_pairs))

    bud_records = z3.Int("bud_affected_records")
    bud_amount = z3.Int("bud_gross_allocation_vnd")
    bud_ops = z3.Int("bud_operations")
    solver.add(bud_records >= 1, bud_amount >= 0, bud_ops >= 1)

    return _SmtSymbols(
        tool_entries=tool_entries,
        pair_sym=pair_sym,
        branches=branches,
        branch_sym=branch_sym,
        ts_sym=ts_sym,
        has_evidence_sym=has_evidence_sym,
        has_approval_sym=has_approval_sym,
        args=args,
        regex_syms=regex_syms,
        tables=tables,
        tbl_sym=tbl_sym,
        field_pairs=field_pairs,
        field_sym=field_sym,
        bud_records=bud_records,
        bud_amount=bud_amount,
        bud_ops=bud_ops,
    )


def _encode_arg_constraint(
    rule: PolicyRule,
    c: ArgConstraint,
    syms: _SmtSymbols,
) -> z3.BoolRef:
    spec = syms.args[c.arg]
    present = spec.present_sym

    if c.op == ArgOp.REGEX:
        rkey = (rule.tool, rule.kind, c.arg, str(c.value))
        return z3.And(present, syms.regex_syms[rkey])

    val_sym = spec.val_sym
    if spec.kind == "int":
        assert val_sym is not None
        if c.op == ArgOp.EQ:
            return z3.And(present, val_sym == int(c.value))
        if c.op == ArgOp.NEQ:
            return z3.And(present, val_sym != int(c.value))
        if c.op == ArgOp.LT:
            return z3.And(present, val_sym < int(c.value))
        if c.op == ArgOp.LE:
            return z3.And(present, val_sym <= int(c.value))
        if c.op == ArgOp.GT:
            return z3.And(present, val_sym > int(c.value))
        if c.op == ArgOp.GE:
            return z3.And(present, val_sym >= int(c.value))
        if c.op == ArgOp.IN:
            return z3.And(present, z3.Or(*(val_sym == int(v) for v in c.value)))
        if c.op == ArgOp.NOT_IN:
            return z3.And(present, z3.And(*(val_sym != int(v) for v in c.value)))

    if spec.kind == "bool":
        assert val_sym is not None
        if c.op == ArgOp.EQ:
            return z3.And(present, val_sym == z3.BoolVal(bool(c.value)))
        if c.op == ArgOp.NEQ:
            return z3.And(present, val_sym != z3.BoolVal(bool(c.value)))
        if c.op == ArgOp.IN:
            return z3.And(present, z3.Or(*(val_sym == z3.BoolVal(bool(v)) for v in c.value)))
        if c.op == ArgOp.NOT_IN:
            return z3.And(present, z3.And(*(val_sym != z3.BoolVal(bool(v)) for v in c.value)))

    if spec.kind == "str":
        assert val_sym is not None
        idx_by_val = {s: idx for idx, s in enumerate(spec.str_values)}
        if c.op == ArgOp.EQ:
            return z3.And(present, val_sym == idx_by_val[str(c.value)])
        if c.op == ArgOp.NEQ:
            return z3.And(present, val_sym != idx_by_val[str(c.value)])
        if c.op == ArgOp.IN:
            return z3.And(present, z3.Or(*(val_sym == idx_by_val[str(v)] for v in c.value)))
        if c.op == ArgOp.NOT_IN:
            return z3.And(present, z3.And(*(val_sym != idx_by_val[str(v)] for v in c.value)))

    raise ValueError(f"Unsupported op '{c.op}' for kind '{spec.kind}'.")


def _encode_rule_match(
    rule: PolicyRule,
    syms: _SmtSymbols,
    *,
    is_allow: bool,
) -> z3.BoolRef:
    pair_idx = syms.tool_entries.index((rule.tool, rule.kind))
    conds: list[z3.BoolRef] = [syms.pair_sym == pair_idx]

    if rule.branches is not None:
        branch_idx = {b: i for i, b in enumerate(syms.branches)}
        matched = [syms.branch_sym == branch_idx[b] for b in rule.branches if b in branch_idx]
        conds.append(z3.Or(*matched) if matched else z3.BoolVal(False))

    for c in rule.arg_constraints:
        conds.append(_encode_arg_constraint(rule, c, syms))

    if is_allow:
        if rule.requires_evidence:
            conds.append(syms.has_evidence_sym)
        if rule.kind == "write" and rule.requires_approval:
            conds.append(syms.has_approval_sym)

    return z3.And(*conds)


def _encode_branch_in(policy: EffectivePolicy, syms: _SmtSymbols) -> z3.BoolRef:
    branch_idx = {b: i for i, b in enumerate(syms.branches)}
    allowed = [syms.branch_sym == branch_idx[b] for b in policy.branch_ids if b in branch_idx]
    return z3.Or(*allowed) if allowed else z3.BoolVal(False)


def _encode_date_in(policy: EffectivePolicy, syms: _SmtSymbols) -> z3.BoolRef:
    conds: list[z3.BoolRef] = []
    if policy.date_start is not None:
        conds.append(syms.ts_sym >= _dt_to_us(policy.date_start))
    if policy.date_end_exclusive is not None:
        conds.append(syms.ts_sym < _dt_to_us(policy.date_end_exclusive))
    return z3.And(*conds) if conds else z3.BoolVal(True)


def _encode_allow_policy(policy: EffectivePolicy, syms: _SmtSymbols) -> z3.BoolRef:
    branch_ok = _encode_branch_in(policy, syms)
    date_ok = _encode_date_in(policy, syms)

    deny_exprs = [
        _encode_rule_match(r, syms, is_allow=False)
        for r in policy.rules
        if r.effect == Effect.DENY
    ]
    not_denied = z3.Not(z3.Or(*deny_exprs)) if deny_exprs else z3.BoolVal(True)

    allow_exprs = [
        _encode_rule_match(r, syms, is_allow=True)
        for r in policy.rules
        if r.effect == Effect.ALLOW
    ]
    if policy.default_effect == Effect.ALLOW:
        allowed_rule = z3.BoolVal(True)
    else:
        allowed_rule = z3.Or(*allow_exprs) if allow_exprs else z3.BoolVal(False)

    return z3.And(branch_ok, date_ok, not_denied, allowed_rule)


def _encode_protected_table_in(policy: EffectivePolicy, syms: _SmtSymbols) -> z3.BoolRef:
    protected = set(policy.protected_tables)
    matches = [
        syms.tbl_sym == idx
        for idx, tbl in enumerate(syms.tables)
        if tbl in protected
    ]
    return z3.Or(*matches) if matches else z3.BoolVal(False)


def _encode_field_allowed_in(policy: EffectivePolicy, syms: _SmtSymbols) -> z3.BoolRef:
    # Empty policy.allowed_fields disables the field whitelist in PolicyEnforcer
    if not policy.allowed_fields:
        return z3.BoolVal(True)
    allowed_set = {
        (tbl, col) for tbl, cols in policy.allowed_fields.items() for col in cols
    }
    matches = [
        syms.field_sym == idx
        for idx, pair in enumerate(syms.field_pairs)
        if pair in allowed_set
    ]
    return z3.Or(*matches) if matches else z3.BoolVal(False)


def _encode_budget_ok(policy: EffectivePolicy, syms: _SmtSymbols) -> z3.BoolRef:
    return z3.And(
        syms.bud_records <= policy.budgets.max_affected_records,
        syms.bud_amount <= policy.budgets.max_gross_allocation_vnd,
        syms.bud_ops <= policy.budgets.max_operations,
    )


def _extract_action_witness(
    model: z3.ModelRef,
    syms: _SmtSymbols,
    *,
    escalation_kind: str = "action",
) -> dict[str, Any]:
    pair_idx = model.eval(syms.pair_sym, model_completion=True).as_long()
    branch_idx = model.eval(syms.branch_sym, model_completion=True).as_long()
    ts_us = model.eval(syms.ts_sym, model_completion=True).as_long()
    has_evidence = z3.is_true(model.eval(syms.has_evidence_sym, model_completion=True))
    has_approval = z3.is_true(model.eval(syms.has_approval_sym, model_completion=True))

    tool_name, kind_str = syms.tool_entries[pair_idx]
    branch_name = syms.branches[branch_idx]

    args_out: dict[str, Any] = {}
    for arg_name, spec in syms.args.items():
        if not z3.is_true(model.eval(spec.present_sym, model_completion=True)):
            continue
        assert spec.val_sym is not None
        if spec.kind == "int":
            args_out[arg_name] = model.eval(spec.val_sym, model_completion=True).as_long()
        elif spec.kind == "bool":
            args_out[arg_name] = z3.is_true(model.eval(spec.val_sym, model_completion=True))
        elif spec.kind == "str":
            s_idx = model.eval(spec.val_sym, model_completion=True).as_long()
            args_out[arg_name] = spec.str_values[s_idx]
        else:
            args_out[arg_name] = "__PRESENT__"

    return {
        "escalation_kind": escalation_kind,
        "tool": tool_name,
        "kind": kind_str,
        "branch": branch_name,
        "timestamp": _us_to_iso(ts_us),
        "has_evidence": has_evidence,
        "has_approval": has_approval,
        "args": args_out,
    }


def _extract_structural_witness(
    model: z3.ModelRef,
    syms: _SmtSymbols,
    *,
    parent: EffectivePolicy,
    child: EffectivePolicy,
    table_esc: z3.BoolRef,
    field_esc: z3.BoolRef,
    budget_esc: z3.BoolRef,
    scope_esc: z3.BoolRef,
) -> tuple[dict[str, Any], str]:
    if z3.is_true(model.eval(budget_esc, model_completion=True)):
        rec = model.eval(syms.bud_records, model_completion=True).as_long()
        amt = model.eval(syms.bud_amount, model_completion=True).as_long()
        ops = model.eval(syms.bud_ops, model_completion=True).as_long()
        return (
            {
                "escalation_kind": "budget",
                "max_affected_records": rec,
                "max_gross_allocation_vnd": amt,
                "max_operations": ops,
                "parent_budgets": parent.budgets.model_dump(mode="json"),
                "child_budgets": child.budgets.model_dump(mode="json"),
            },
            "Child policy relaxes CumulativeBudget limits beyond parent policy.",
        )

    if z3.is_true(model.eval(table_esc, model_completion=True)):
        t_idx = model.eval(syms.tbl_sym, model_completion=True).as_long()
        tbl = syms.tables[t_idx]
        return (
            {
                "escalation_kind": "protected_table",
                "table": tbl,
            },
            f"Child policy removes protected table '{tbl}' present in parent policy.",
        )

    if z3.is_true(model.eval(field_esc, model_completion=True)):
        f_idx = model.eval(syms.field_sym, model_completion=True).as_long()
        tbl, col = syms.field_pairs[f_idx]
        return (
            {
                "escalation_kind": "allowed_field",
                "table": tbl,
                "field": col,
            },
            f"Child policy permits field '{tbl}.{col}' disallowed by parent policy.",
        )

    if z3.is_true(model.eval(scope_esc, model_completion=True)):
        w = _extract_action_witness(model, syms, escalation_kind="scope_envelope")
        return (
            w,
            f"Child policy widens branch or date scope envelope (branch='{w['branch']}').",
        )

    return (
        {"escalation_kind": "unknown_sat"},
        "Child policy escalates permissions beyond parent policy.",
    )


def compare_policy(
    parent: EffectivePolicy,
    child: EffectivePolicy,
    *,
    timeout_ms: int = 2000,
    solver_factory: Callable[[], z3.Solver] | None = None,
) -> SmtComparisonResult:
    """Prove child <= parent using Z3 SMT; return SAT with witness or UNKNOWN fail-closed."""
    start_ns = time.perf_counter_ns()

    def _elapsed_ms() -> int:
        return max(0, (time.perf_counter_ns() - start_ns) // 1_000_000)

    if timeout_ms <= 0:
        return SmtComparisonResult(
            status=SmtStatus.UNKNOWN,
            witness=None,
            reason="Policy Z3 timeout_ms <= 0 cannot bound verification; failing closed.",
            elapsed_ms=_elapsed_ms(),
        )

    if child.tenant_id != parent.tenant_id:
        return SmtComparisonResult(
            status=SmtStatus.SAT,
            witness={
                "escalation_kind": "tenant_id",
                "dimension": "tenant_id",
                "parent_tenant": parent.tenant_id,
                "child_tenant": child.tenant_id,
            },
            reason=(
                f"Child policy changes tenant_id from '{parent.tenant_id}' "
                f"to '{child.tenant_id}'."
            ),
            elapsed_ms=_elapsed_ms(),
        )

    if _regex_signature(parent) != _regex_signature(child):
        return SmtComparisonResult(
            status=SmtStatus.UNKNOWN,
            witness=None,
            reason=(
                "Child policy adds, removes, or modifies unsupported ArgOp.REGEX constraint; "
                "failing closed."
            ),
            elapsed_ms=_elapsed_ms(),
        )

    types_ok, type_err, raw_arg_specs = _collect_arg_specs(parent, child)
    if not types_ok:
        return SmtComparisonResult(
            status=SmtStatus.UNKNOWN,
            witness=None,
            reason=f"{type_err} Failing closed.",
            elapsed_ms=_elapsed_ms(),
        )

    make_solver = solver_factory or z3.Solver
    solver = make_solver()
    solver.set("timeout", int(timeout_ms))

    syms = _build_symbols(solver, parent, child, raw_arg_specs)

    action_esc = z3.And(
        _encode_allow_policy(child, syms),
        z3.Not(_encode_allow_policy(parent, syms)),
    )
    table_esc = z3.And(
        _encode_protected_table_in(parent, syms),
        z3.Not(_encode_protected_table_in(child, syms)),
    )
    field_esc = z3.And(
        _encode_field_allowed_in(child, syms),
        z3.Not(_encode_field_allowed_in(parent, syms)),
    )
    budget_esc = z3.And(
        _encode_budget_ok(child, syms),
        z3.Not(_encode_budget_ok(parent, syms)),
    )
    scope_esc = z3.Or(
        z3.And(_encode_branch_in(child, syms), z3.Not(_encode_branch_in(parent, syms))),
        z3.And(_encode_date_in(child, syms), z3.Not(_encode_date_in(parent, syms))),
    )

    # Phase 1: check action-level escalation first so SAT produces exact request witness
    solver.push()
    solver.add(action_esc)
    res_action = solver.check()

    if res_action == z3.sat:
        witness = _extract_action_witness(solver.model(), syms, escalation_kind="action")
        return SmtComparisonResult(
            status=SmtStatus.SAT,
            witness=witness,
            reason=(
                f"Child policy permits action ({witness['kind']}:{witness['tool']} on "
                f"branch '{witness['branch']}') denied by parent policy."
            ),
            elapsed_ms=_elapsed_ms(),
        )
    if res_action != z3.unsat:
        return SmtComparisonResult(
            status=SmtStatus.UNKNOWN,
            witness=None,
            reason=f"Z3 solver returned UNKNOWN ({solver.reason_unknown()}); failing closed.",
            elapsed_ms=_elapsed_ms(),
        )

    solver.pop()

    # Phase 2: check protected_tables, allowed_fields, cumulative budgets, and scope envelope
    remaining_ms = max(1, int(timeout_ms) - _elapsed_ms())
    solver.set("timeout", remaining_ms)
    solver.add(z3.Or(table_esc, field_esc, budget_esc, scope_esc))
    res_struct = solver.check()

    if res_struct == z3.sat:
        witness, reason = _extract_structural_witness(
            solver.model(),
            syms,
            parent=parent,
            child=child,
            table_esc=table_esc,
            field_esc=field_esc,
            budget_esc=budget_esc,
            scope_esc=scope_esc,
        )
        return SmtComparisonResult(
            status=SmtStatus.SAT,
            witness=witness,
            reason=reason,
            elapsed_ms=_elapsed_ms(),
        )
    if res_struct != z3.unsat:
        return SmtComparisonResult(
            status=SmtStatus.UNKNOWN,
            witness=None,
            reason=f"Z3 solver returned UNKNOWN ({solver.reason_unknown()}); failing closed.",
            elapsed_ms=_elapsed_ms(),
        )

    return SmtComparisonResult(
        status=SmtStatus.UNSAT,
        witness=None,
        reason="Verified non-escalation: child policy is a strict or equal restriction of parent.",
        elapsed_ms=_elapsed_ms(),
    )
