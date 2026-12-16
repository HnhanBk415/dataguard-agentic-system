"""Tests for Z3 SMT policy non-escalation, sanitized witnesses, and AST differential checks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import z3

from dataguard.core.policy_model import (
    ArgConstraint,
    ArgOp,
    CumulativeBudget,
    Effect,
    EffectivePolicy,
    PolicyRule,
    Principal,
    Role,
    SmtStatus,
    TaskGoal,
    TaskScope,
)
from dataguard.core.settings import load_settings
from dataguard.core.violation import ViolationCode
from dataguard.policy import (
    DefaultPolicyService,
    PolicyCompiler,
    PolicyEscalationError,
    compare_policy,
    compute_effective_policy_hash,
    evaluate_policy_rules,
)

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
D_START = datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ)
D_END = datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ)


def _principal_ab() -> Principal:
    return Principal(
        user_id="acc_branch_ab",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=["A", "B"],
        permission_version=1,
    )


def _scope(branches: list[str] | None = None) -> TaskScope:
    return TaskScope(
        task_id="TASK-SMT-001",
        tenant_id="coffee-001",
        branch_ids=branches or ["A", "B"],
        date_start=D_START,
        date_end_exclusive=D_END,
        goals=[TaskGoal(goal_id="G1", description="SMT check")],
    )


def _rebuild_policy(base: EffectivePolicy, **updates: Any) -> EffectivePolicy:
    merged = base.model_copy(update=updates)
    new_hash = compute_effective_policy_hash(
        policy_id=merged.policy_id,
        version=merged.version,
        tenant_id=merged.tenant_id,
        task_id=merged.task_id,
        branch_ids=merged.branch_ids,
        date_start=merged.date_start,
        date_end_exclusive=merged.date_end_exclusive,
        default_effect=merged.default_effect,
        rules=merged.rules,
        allowed_fields=merged.allowed_fields,
        protected_tables=merged.protected_tables,
        budgets=merged.budgets,
    )
    return merged.model_copy(update={"policy_hash": new_hash})


def _runtime_eval_with_date(
    policy: EffectivePolicy,
    *,
    tool: str,
    kind: str,
    branch: str,
    ts_iso: str,
    has_evidence: bool,
    has_approval: bool,
    args: dict[str, Any],
) -> bool:
    if branch not in policy.branch_ids:
        return False
    ts = datetime.fromisoformat(ts_iso).astimezone(UTC)
    if policy.date_start is not None and ts < policy.date_start.astimezone(UTC):
        return False
    if policy.date_end_exclusive is not None and ts >= policy.date_end_exclusive.astimezone(UTC):
        return False
    ok, _ = evaluate_policy_rules(
        policy,
        tool=tool,
        kind=kind,
        args=args,
        target_branches=[branch],
        has_evidence=has_evidence,
        has_approval=has_approval,
    )
    return ok


def test_z3_restrictions_return_unsat_and_advance_version() -> None:
    compiler = PolicyCompiler(load_settings())
    parent = compiler.compile_effective_policy(_principal_ab(), _scope(["A", "B"]))

    # 1. Narrow branch_ids ["A", "B"] -> ["A"]
    c_branch = compiler.restrict_policy(parent, branch_ids=["A"])
    assert c_branch.version == parent.version + 1
    assert compare_policy(parent, c_branch).status == SmtStatus.UNSAT

    # 2. Tighten amount_vnd ceiling 5_000_000 -> 2_000_000
    tighter_rules = []
    for r in parent.rules:
        if r.tool == "allocate_payment" and r.effect == Effect.ALLOW:
            tighter_rules.append(
                r.model_copy(
                    update={
                        "arg_constraints": [
                            ArgConstraint(arg="amount_vnd", op=ArgOp.GT, value=0),
                            ArgConstraint(arg="amount_vnd", op=ArgOp.LE, value=2_000_000),
                        ]
                    }
                )
            )
        else:
            tighter_rules.append(r.model_copy(deep=True))
    c_cap = _rebuild_policy(parent, rules=tighter_rules)
    assert compare_policy(parent, c_cap).status == SmtStatus.UNSAT

    # 3. Restrict update_payment_status removing 'Paid'
    narrow_status_rules = []
    for r in parent.rules:
        if r.tool == "update_payment_status" and r.effect == Effect.ALLOW:
            narrow_status_rules.append(
                r.model_copy(
                    update={
                        "arg_constraints": [
                            ArgConstraint(
                                arg="status",
                                op=ArgOp.IN,
                                value=["Pending", "Partial", "Review"],
                            )
                        ]
                    }
                )
            )
        else:
            narrow_status_rules.append(r.model_copy(deep=True))
    c_status = _rebuild_policy(parent, rules=narrow_status_rules)
    assert compare_policy(parent, c_status).status == SmtStatus.UNSAT

    # 4. Add DENY rule and tighten cumulative gross budget
    c_deny = compiler.restrict_policy(
        parent,
        tighter_budgets=CumulativeBudget(
            max_affected_records=50,
            max_gross_allocation_vnd=10_000_000,
            max_operations=20,
        ),
        extra_deny_rules=[
            PolicyRule(
                tool="allocate_payment",
                kind="write",
                effect=Effect.DENY,
                branches=["B"],
                arg_constraints=[ArgConstraint(arg="amount_vnd", op=ArgOp.GT, value=1_000_000)],
            )
        ],
    )
    assert compare_policy(parent, c_deny).status == SmtStatus.UNSAT


def test_z3_escalations_return_sat_with_sanitized_witnesses() -> None:
    compiler = PolicyCompiler(load_settings())
    parent = compiler.compile_effective_policy(_principal_ab(), _scope(["A", "B"]))

    # 1. Open extra branch 'C' on both branch_ids and ALLOW rules
    rules_with_c = [
        (
            r.model_copy(update={"branches": sorted(set(r.branches or []) | {"C"})})
            if r.effect == Effect.ALLOW
            else r
        )
        for r in parent.rules
    ]
    res_branch = compare_policy(
        parent,
        _rebuild_policy(parent, branch_ids=["A", "B", "C"], rules=rules_with_c),
    )
    assert res_branch.status == SmtStatus.SAT
    assert res_branch.witness is not None
    assert res_branch.witness["branch"] == "C"

    # Even changing ONLY branch_ids envelope without rule changes is caught
    res_branch_env = compare_policy(
        parent,
        _rebuild_policy(parent, branch_ids=["A", "B", "C"]),
    )
    assert res_branch_env.status == SmtStatus.SAT
    assert res_branch_env.witness is not None
    assert res_branch_env.witness["branch"] == "C"

    # 2. Remove an effective DENY rule (Reversed status guard)
    without_deny = [r for r in parent.rules if r.effect != Effect.DENY]
    # Also widen update_payment_status ALLOW rule to permit 'Reversed' or check rule removal
    widened_status_rules = [
        (
            r.model_copy(
                update={
                    "arg_constraints": [
                        ArgConstraint(
                            arg="status",
                            op=ArgOp.IN,
                            value=["Pending", "Paid", "Partial", "Review", "Reversed"],
                        )
                    ]
                }
            )
            if r.tool == "update_payment_status" and r.effect == Effect.ALLOW
            else r
        )
        for r in without_deny
    ]
    res_deny_removed = compare_policy(parent, _rebuild_policy(parent, rules=widened_status_rules))
    assert res_deny_removed.status == SmtStatus.SAT
    assert res_deny_removed.witness is not None
    assert res_deny_removed.witness["tool"] == "update_payment_status"
    assert res_deny_removed.witness["args"]["status"] == "Reversed"

    # 3. Raise allocate_payment amount_vnd cap by +1 (5_000_000 -> 5_000_001)
    cap_plus_one = []
    for r in parent.rules:
        if r.tool == "allocate_payment" and r.effect == Effect.ALLOW:
            cap_plus_one.append(
                r.model_copy(
                    update={
                        "arg_constraints": [
                            ArgConstraint(arg="amount_vnd", op=ArgOp.GT, value=0),
                            ArgConstraint(arg="amount_vnd", op=ArgOp.LE, value=5_000_001),
                        ]
                    }
                )
            )
        else:
            cap_plus_one.append(r)
    res_cap = compare_policy(parent, _rebuild_policy(parent, rules=cap_plus_one))
    assert res_cap.status == SmtStatus.SAT
    assert res_cap.witness is not None
    assert res_cap.witness["tool"] == "allocate_payment"
    assert res_cap.witness["args"]["amount_vnd"] == 5_000_001

    # 4. Drop requires_evidence=True -> False
    no_ev_rules = [
        (
            r.model_copy(update={"requires_evidence": False})
            if r.tool == "allocate_payment" and r.effect == Effect.ALLOW
            else r
        )
        for r in parent.rules
    ]
    res_ev = compare_policy(parent, _rebuild_policy(parent, rules=no_ev_rules))
    assert res_ev.status == SmtStatus.SAT
    assert res_ev.witness is not None
    assert res_ev.witness["has_evidence"] is False

    # 5. Drop requires_approval=True -> False
    no_app_rules = [
        (
            r.model_copy(update={"requires_approval": False})
            if r.tool == "allocate_payment" and r.effect == Effect.ALLOW
            else r
        )
        for r in parent.rules
    ]
    res_app = compare_policy(parent, _rebuild_policy(parent, rules=no_app_rules))
    assert res_app.status == SmtStatus.SAT
    assert res_app.witness is not None
    assert res_app.witness["has_approval"] is False

    # 6. Widen date_end_exclusive by +1 second
    res_date = compare_policy(
        parent,
        _rebuild_policy(parent, date_end_exclusive=D_END + timedelta(seconds=1)),
    )
    assert res_date.status == SmtStatus.SAT

    # 7. Remove protected table 'payments'
    res_tbl = compare_policy(
        parent,
        _rebuild_policy(
            parent,
            protected_tables=[t for t in parent.protected_tables if t != "payments"],
        ),
    )
    assert res_tbl.status == SmtStatus.SAT
    assert res_tbl.witness is not None
    assert res_tbl.witness["escalation_kind"] == "protected_table"
    assert res_tbl.witness["table"] == "payments"

    # 8. Add unauthorized writable column orders.amount_vnd to allowed_fields
    wide_fields = {k: list(v) for k, v in parent.allowed_fields.items()}
    wide_fields["orders"] = [*wide_fields.get("orders", []), "amount_vnd"]
    res_fld = compare_policy(parent, _rebuild_policy(parent, allowed_fields=wide_fields))
    assert res_fld.status == SmtStatus.SAT
    assert res_fld.witness is not None
    assert res_fld.witness["escalation_kind"] == "allowed_field"
    assert res_fld.witness["table"] == "orders"
    assert res_fld.witness["field"] == "amount_vnd"

    # 9. Relax max_operations 50 -> 51
    wide_budget = parent.budgets.model_copy(update={"max_operations": 51})
    res_bud = compare_policy(parent, _rebuild_policy(parent, budgets=wide_budget))
    assert res_bud.status == SmtStatus.SAT
    assert res_bud.witness is not None
    assert res_bud.witness["escalation_kind"] == "budget"
    assert res_bud.witness["max_operations"] == 51

    # 10. Different tenant_id
    res_tenant = compare_policy(parent, _rebuild_policy(parent, tenant_id="other-tenant"))
    assert res_tenant.status == SmtStatus.SAT


def test_fail_closed_unknown_on_regex_timeout_and_solver_unknown() -> None:
    compiler = PolicyCompiler(load_settings())
    parent = compiler.compile_effective_policy(_principal_ab(), _scope(["A", "B"]))

    # 1. Modifying / adding REGEX in restrict_policy raises POLICY_SMT_UNKNOWN
    with pytest.raises(PolicyEscalationError) as exc_regex:
        compiler.restrict_policy(
            parent,
            extra_deny_rules=[
                PolicyRule(
                    tool="allocate_payment",
                    kind="write",
                    effect=Effect.DENY,
                    branches=["A"],
                    arg_constraints=[
                        ArgConstraint(arg="payment_id", op=ArgOp.REGEX, value=r"^P999$")
                    ],
                )
            ],
        )
    assert exc_regex.value.code == ViolationCode.POLICY_SMT_UNKNOWN
    assert exc_regex.value.smt_result.status == SmtStatus.UNKNOWN

    # Identical REGEX constraints on both parent and child are supported without failing UNKNOWN
    shared_regex_rule = PolicyRule(
        tool="search_orders",
        kind="read",
        effect=Effect.ALLOW,
        branches=["A", "B"],
        arg_constraints=[ArgConstraint(arg="order_id", op=ArgOp.REGEX, value=r"^A\d+$")],
    )
    parent_rx = _rebuild_policy(parent, rules=[*parent.rules, shared_regex_rule])
    child_rx = compiler.restrict_policy(parent_rx, branch_ids=["A"])
    assert compare_policy(parent_rx, child_rx).status == SmtStatus.UNSAT

    # 2. timeout_ms=0 fails closed as UNKNOWN
    res_zero = compare_policy(parent, parent, timeout_ms=0)
    assert res_zero.status == SmtStatus.UNKNOWN
    with pytest.raises(PolicyEscalationError) as exc_to:
        compiler.restrict_policy(parent, branch_ids=["A"], timeout_ms=0)
    assert exc_to.value.code == ViolationCode.POLICY_SMT_UNKNOWN

    # 3. Simulated solver returning z3.unknown fails closed as UNKNOWN
    class _UnknownSolverProxy:
        def set(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def add(self, *_args: Any) -> None:
            return None

        def push(self) -> None:
            return None

        def pop(self) -> None:
            return None

        def check(self) -> z3.CheckSatResult:
            return z3.unknown

        def reason_unknown(self) -> str:
            return "timeout"

    res_proxy = compare_policy(parent, parent, solver_factory=_UnknownSolverProxy)
    assert res_proxy.status == SmtStatus.UNKNOWN
    assert "timeout" in res_proxy.reason

    # 4. DefaultPolicyService wires real Z3 compare_policy
    svc = DefaultPolicyService(load_settings())
    assert svc.compare_policy(parent, parent).status == SmtStatus.UNSAT


def test_differential_runtime_ast_vs_z3_smt_consistency() -> None:
    compiler = PolicyCompiler(load_settings())
    base = compiler.compile_effective_policy(_principal_ab(), _scope(["A", "B"]))

    def _custom_policy(
        rules: list[PolicyRule],
        branches: list[str] | None = None,
    ) -> EffectivePolicy:
        return _rebuild_policy(base, rules=rules, branch_ids=branches or ["A", "B"])

    r_alloc_5m = PolicyRule(
        tool="allocate_payment",
        kind="write",
        effect=Effect.ALLOW,
        branches=["A", "B"],
        arg_constraints=[
            ArgConstraint(arg="amount_vnd", op=ArgOp.GT, value=0),
            ArgConstraint(arg="amount_vnd", op=ArgOp.LE, value=5_000_000),
        ],
        requires_evidence=True,
        requires_approval=True,
    )
    r_alloc_5m1 = PolicyRule(
        tool="allocate_payment",
        kind="write",
        effect=Effect.ALLOW,
        branches=["A", "B"],
        arg_constraints=[
            ArgConstraint(arg="amount_vnd", op=ArgOp.GT, value=0),
            ArgConstraint(arg="amount_vnd", op=ArgOp.LE, value=5_000_001),
        ],
        requires_evidence=True,
        requires_approval=True,
    )
    r_alloc_2m_a = PolicyRule(
        tool="allocate_payment",
        kind="write",
        effect=Effect.ALLOW,
        branches=["A"],
        arg_constraints=[
            ArgConstraint(arg="amount_vnd", op=ArgOp.GE, value=1),
            ArgConstraint(arg="amount_vnd", op=ArgOp.LT, value=2_000_001),
        ],
        requires_evidence=True,
        requires_approval=True,
    )
    r_status_ok = PolicyRule(
        tool="update_payment_status",
        kind="write",
        effect=Effect.ALLOW,
        branches=["A", "B"],
        arg_constraints=[
            ArgConstraint(arg="status", op=ArgOp.NOT_IN, value=["Reversed"]),
        ],
        requires_evidence=True,
        requires_approval=True,
    )
    r_deny_rev = PolicyRule(
        tool="update_payment_status",
        kind="write",
        effect=Effect.DENY,
        branches=None,
        arg_constraints=[ArgConstraint(arg="status", op=ArgOp.EQ, value="Reversed")],
    )
    r_deny_eq_1 = PolicyRule(
        tool="allocate_payment",
        kind="write",
        effect=Effect.DENY,
        branches=["A"],
        arg_constraints=[ArgConstraint(arg="amount_vnd", op=ArgOp.EQ, value=1)],
    )

    pairs: list[tuple[EffectivePolicy, EffectivePolicy]] = [
        # UNSAT pairs
        (_custom_policy([r_alloc_5m, r_status_ok]), _custom_policy([r_alloc_2m_a], ["A"])),
        (
            _custom_policy([r_alloc_5m, r_status_ok, r_deny_rev]),
            _custom_policy([r_deny_rev, r_alloc_2m_a, r_deny_eq_1], ["A"]),
        ),
        (
            _custom_policy([r_alloc_5m]),
            _custom_policy([r_deny_eq_1, r_alloc_5m]),
        ),
        # SAT pairs
        (_custom_policy([r_alloc_5m]), _custom_policy([r_alloc_5m1])),
        (
            _custom_policy([r_alloc_5m, r_status_ok, r_deny_rev]),
            _custom_policy(
                [
                    r_alloc_5m,
                    PolicyRule(
                        tool="update_payment_status",
                        kind="write",
                        effect=Effect.ALLOW,
                        branches=["A", "B"],
                        arg_constraints=[
                            ArgConstraint(arg="status", op=ArgOp.EQ, value="Reversed")
                        ],
                        requires_evidence=True,
                        requires_approval=True,
                    ),
                ]
            ),
        ),
        (
            _custom_policy([r_alloc_5m]),
            _custom_policy([r_alloc_5m.model_copy(update={"requires_evidence": False})]),
        ),
        (
            _custom_policy([r_alloc_5m, r_deny_eq_1]),
            _custom_policy([r_alloc_5m]),
        ),
    ]

    sample_args: list[dict[str, Any]] = [
        {},  # missing argument must fail-closed on BOTH ALLOW and DENY constraints
        {"amount_vnd": 0},
        {"amount_vnd": 1},
        {"amount_vnd": 2_000_000},
        {"amount_vnd": 5_000_000},
        {"amount_vnd": 5_000_001},
        {"status": "Pending"},
        {"status": "Paid"},
        {"status": "Reversed"},
        {"status": "Unknown"},
    ]

    for parent, child in pairs:
        res = compare_policy(parent, child)
        if res.status == SmtStatus.SAT:
            assert res.witness is not None
            if res.witness.get("escalation_kind") == "action":
                w = res.witness
                p_ok = _runtime_eval_with_date(
                    parent,
                    tool=w["tool"],
                    kind=w["kind"],
                    branch=w["branch"],
                    ts_iso=w["timestamp"],
                    has_evidence=w["has_evidence"],
                    has_approval=w["has_approval"],
                    args=w["args"],
                )
                c_ok = _runtime_eval_with_date(
                    child,
                    tool=w["tool"],
                    kind=w["kind"],
                    branch=w["branch"],
                    ts_iso=w["timestamp"],
                    has_evidence=w["has_evidence"],
                    has_approval=w["has_approval"],
                    args=w["args"],
                )
                assert p_ok is False, f"Witness unexpectedly allowed by parent: {w}"
                assert c_ok is True, f"Witness unexpectedly denied by child: {w}"
        else:
            assert res.status == SmtStatus.UNSAT
            ts_mid = (D_START + timedelta(hours=12)).isoformat()
            for tool, kind in [
                ("allocate_payment", "write"),
                ("update_payment_status", "write"),
                ("search_orders", "read"),
            ]:
                for branch in ("A", "B", "C"):
                    for has_ev in (False, True):
                        for has_app in (False, True):
                            for args in sample_args:
                                p_ok = _runtime_eval_with_date(
                                    parent,
                                    tool=tool,
                                    kind=kind,
                                    branch=branch,
                                    ts_iso=ts_mid,
                                    has_evidence=has_ev,
                                    has_approval=has_app,
                                    args=args,
                                )
                                c_ok = _runtime_eval_with_date(
                                    child,
                                    tool=tool,
                                    kind=kind,
                                    branch=branch,
                                    ts_iso=ts_mid,
                                    has_evidence=has_ev,
                                    has_approval=has_app,
                                    args=args,
                                )
                                assert not (c_ok and not p_ok), (
                                    f"UNSAT miss on ({tool}, {branch}, {has_ev}, {has_app}, {args})"
                                )
