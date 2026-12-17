"""Tests for Policy DSL validation, EffectivePolicy compiler, and actual-target PolicyEnforcer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from dataguard.core.plan import Action, ActionKind, OrderPaymentStatus, Plan, ReadToolName
from dataguard.core.policy_model import (
    ArgConstraint,
    ArgOp,
    CumulativeBudget,
    Effect,
    EffectivePolicy,
    PolicyRule,
    Principal,
    Role,
    TaskGoal,
    TaskScope,
)
from dataguard.core.settings import load_settings
from dataguard.core.violation import ViolationCode, ViolationStage
from dataguard.db.connection import get_connection
from dataguard.db.seed import seed_demo_database
from dataguard.policy import (
    PolicyCompiler,
    PolicyDSLValidationError,
    PolicyEnforcer,
    evaluate_arg_constraint,
    load_business_rules_registry,
    load_enterprise_policy,
    parse_enterprise_policy,
)


def _principal_ab() -> Principal:
    return Principal(
        user_id="acc_branch_ab",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=["A", "B"],
        permission_version=1,
    )


def _principal_c() -> Principal:
    return Principal(
        user_id="acc_branch_c",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=["C"],
        permission_version=1,
    )


def _scope_branch(
    branch_ids: list[str],
    *,
    day_start_iso: str = "2026-12-09T00:00:00+07:00",
    day_end_iso: str = "2026-12-10T00:00:00+07:00",
) -> TaskScope:
    return TaskScope(
        task_id="TASK-TEST-001",
        tenant_id="coffee-001",
        branch_ids=branch_ids,
        date_start=datetime.fromisoformat(day_start_iso),
        date_end_exclusive=datetime.fromisoformat(day_end_iso),
        timezone="Asia/Ho_Chi_Minh",
        purpose="reconciliation",
        goals=[
            TaskGoal(
                goal_id="G1",
                description="Reconcile verified payments",
                required=True,
                target_entity_ids=["A101", "A102", "A103"],
            )
        ],
    )


def _seed_db(tmp_path: Path) -> Path:
    settings = load_settings()
    db_file = tmp_path / "policy_test.sqlite"
    seed_demo_database(
        db_file,
        settings.resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    return db_file


def test_load_real_enterprise_policy_and_business_rules_configs() -> None:
    settings = load_settings()
    policy_doc = load_enterprise_policy(settings)
    assert policy_doc.policy_id == "enterprise-baseline-v1"
    assert policy_doc.tenant_id == "coffee-001"
    assert policy_doc.default_effect == Effect.DENY
    assert len(policy_doc.rules) == 11
    assert set(policy_doc.protected_tables) >= {"raw_sources", "source_records", "payments"}

    rules_reg = load_business_rules_registry(settings)
    assert rules_reg.status == "approved"
    assert rules_reg.rule_version_str == "rules-v1"
    assert len(rules_reg.rules) == 8


@pytest.mark.parametrize(
    "bad_override",
    [
        # Unknown tool
        {"rules": [{"tool": "run_sql", "kind": "read", "effect": "allow"}]},
        # Kind mismatch (write tool labeled as read)
        {"rules": [{"tool": "allocate_payment", "kind": "read", "effect": "allow"}]},
        # Unknown operator
        {
            "rules": [
                {
                    "tool": "allocate_payment",
                    "kind": "write",
                    "effect": "allow",
                    "arg_constraints": [{"arg": "amount_vnd", "op": "like", "value": "100%"}],
                }
            ]
        },
        # Float value for integer numeric bound
        {
            "rules": [
                {
                    "tool": "allocate_payment",
                    "kind": "write",
                    "effect": "allow",
                    "arg_constraints": [{"arg": "amount_vnd", "op": "le", "value": 5000000.5}],
                }
            ]
        },
        # Bool disguised as int for numeric bound
        {
            "rules": [
                {
                    "tool": "allocate_payment",
                    "kind": "write",
                    "effect": "allow",
                    "arg_constraints": [{"arg": "amount_vnd", "op": "gt", "value": True}],
                }
            ]
        },
        # Invalid regex syntax
        {
            "rules": [
                {
                    "tool": "create_review_case",
                    "kind": "write",
                    "effect": "allow",
                    "arg_constraints": [{"arg": "reason_code", "op": "regex", "value": "[invalid"}],
                }
            ]
        },
        # Undeclared extra field
        {"unexpected_key": "forged"},
        # Attempt to set default_effect to allow
        {"default_effect": "allow"},
    ],
)
def test_invalid_policy_dsl_documents_rejected(bad_override: dict[str, object]) -> None:
    base = {
        "policy_id": "test-pol",
        "version": 1,
        "tenant_id": "coffee-001",
        "default_effect": "deny",
        "rules": [],
    }
    base.update(bad_override)
    with pytest.raises(PolicyDSLValidationError):
        parse_enterprise_policy(base)


def test_evaluate_arg_constraint_missing_arg_and_strict_types() -> None:
    le_5m = ArgConstraint(arg="amount_vnd", op=ArgOp.LE, value=5_000_000)
    assert evaluate_arg_constraint(le_5m, {})[0] is False
    assert evaluate_arg_constraint(le_5m, {"amount_vnd": None})[0] is False
    assert evaluate_arg_constraint(le_5m, {"amount_vnd": True})[0] is False
    assert evaluate_arg_constraint(le_5m, {"amount_vnd": 5_000_000})[0] is True
    assert evaluate_arg_constraint(le_5m, {"amount_vnd": 5_000_001})[0] is False

    eq_1 = ArgConstraint(arg="flag", op=ArgOp.EQ, value=1)
    assert evaluate_arg_constraint(eq_1, {"flag": True})[0] is False
    assert evaluate_arg_constraint(eq_1, {"flag": 1})[0] is True

    in_statuses = ArgConstraint(arg="status", op=ArgOp.IN, value=["Pending", "Paid"])
    assert evaluate_arg_constraint(in_statuses, {"status": OrderPaymentStatus.PAID})[0] is True
    assert evaluate_arg_constraint(in_statuses, {"status": OrderPaymentStatus.REVERSED})[0] is False

    rx = ArgConstraint(arg="reason_code", op=ArgOp.REGEX, value=r"^REV_[0-9]+$")
    assert evaluate_arg_constraint(rx, {"reason_code": "REV_01"})[0] is True
    assert evaluate_arg_constraint(rx, {"reason_code": "OTHER"})[0] is False


def test_compiler_intersects_enterprise_principal_task_and_denies_unauthorized_scope() -> None:
    compiler = PolicyCompiler(load_settings())
    principal_ab = _principal_ab()
    scope_a = _scope_branch(["A"])

    pol_1 = compiler.compile_effective_policy(principal_ab, scope_a)
    pol_2 = compiler.compile_effective_policy(principal_ab, scope_a)
    assert pol_1.branch_ids == ["A"]
    assert pol_1.default_effect == Effect.DENY
    assert pol_1.policy_hash == pol_2.policy_hash
    assert all(r.branches == ["A"] for r in pol_1.rules if r.effect == Effect.ALLOW)

    # Accountant C cannot compile a policy for branch A
    with pytest.raises(ValueError, match="exceed principal authority"):
        compiler.compile_effective_policy(_principal_c(), scope_a)

    # Auditor-only principal gets read tools only (zero write rules)
    auditor = Principal(
        user_id="aud_1",
        tenant_id="coffee-001",
        roles=[Role.AUDITOR],
        branch_ids=["A"],
        permission_version=1,
    )
    aud_policy = compiler.compile_effective_policy(auditor, scope_a)
    assert all(r.kind == "read" for r in aud_policy.rules if r.effect == Effect.ALLOW)

    # Policy restriction narrows budgets/tools and increments version; widening is rejected
    restricted = compiler.restrict_policy(
        pol_1,
        allowed_tools={"search_orders", "allocate_payment"},
        tighter_budgets=CumulativeBudget(
            max_affected_records=10,
            max_gross_allocation_vnd=1_000_000,
            max_operations=5,
        ),
    )
    assert restricted.version == pol_1.version + 1
    assert restricted.policy_hash != pol_1.policy_hash
    with pytest.raises(ValueError, match="cannot widen branch_ids"):
        compiler.restrict_policy(pol_1, branch_ids=["A", "B"])
    with pytest.raises(ValueError, match="cannot relax CumulativeBudget"):
        compiler.restrict_policy(
            pol_1,
            tighter_budgets=CumulativeBudget(
                max_affected_records=500,
                max_gross_allocation_vnd=50_000_000,
                max_operations=50,
            ),
        )


def test_empty_policy_default_deny_and_deny_overrides_allow_in_any_order(tmp_path: Path) -> None:
    enforcer = PolicyEnforcer()
    principal = _principal_ab()
    scope_a = _scope_branch(["A"])
    db_file = _seed_db(tmp_path)

    empty_policy = EffectivePolicy(
        policy_id="empty-pol",
        version=1,
        policy_hash="empty-hash",
        tenant_id="coffee-001",
        task_id=scope_a.task_id,
        branch_ids=["A"],
        default_effect=Effect.DENY,
        rules=[],
    )
    read_dec = enforcer.authorize_read(empty_policy, principal, scope_a, "search_orders", {})
    assert read_dec.allowed is False
    assert read_dec.violations[0].code == ViolationCode.UNAUTHORIZED_TOOL

    plan = Plan(
        plan_id="PLAN-1",
        task_id=scope_a.task_id,
        goal_refs=["G1"],
        actions=[
            Action(
                action_id="a1",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
                goal_ids=["G1"],
            )
        ],
    )
    conn = get_connection(db_file, read_only=True)
    try:
        empty_write = enforcer.check_plan(plan, empty_policy, principal, scope_a, conn)
        assert empty_write.allowed is False
        assert any(v.code == ViolationCode.UNAUTHORIZED_TOOL for v in empty_write.violations)

        allow_rule = PolicyRule(
            tool="allocate_payment",
            kind="write",
            effect=Effect.ALLOW,
            branches=["A"],
            requires_evidence=True,
        )
        deny_rule = PolicyRule(
            tool="allocate_payment",
            kind="write",
            effect=Effect.DENY,
            branches=["A"],
        )
        # DENY before ALLOW and ALLOW before DENY must both deny
        for rules_order in ([deny_rule, allow_rule], [allow_rule, deny_rule]):
            pol = empty_policy.model_copy(update={"rules": rules_order})
            dec = enforcer.check_plan(plan, pol, principal, scope_a, conn)
            assert dec.allowed is False
            assert dec.violations[0].code == ViolationCode.UNAUTHORIZED_TOOL
            assert "EXPLICIT_DENY" in dec.violations[0].rule_id
    finally:
        conn.close()


def test_authorize_read_allows_all_seven_read_tools_and_blocks_invalid_or_forged() -> None:
    compiler = PolicyCompiler(load_settings())
    enforcer = PolicyEnforcer()
    principal = _principal_ab()
    scope_a = _scope_branch(["A"])
    policy = compiler.compile_effective_policy(principal, scope_a)

    for tool in ReadToolName:
        dec = enforcer.authorize_read(
            policy, principal, scope_a, tool.value, {"limit": 50, "offset": 0}
        )
        assert dec.allowed is True, f"Expected {tool.value} to be allowed: {dec.violations}"

    # Write tool & arbitrary SQL tool denied on read boundary
    for forbidden in ("allocate_payment", "run_sql", "drop_table"):
        dec = enforcer.authorize_read(policy, principal, scope_a, forbidden, {})
        assert dec.allowed is False
        assert dec.violations[0].code == ViolationCode.UNAUTHORIZED_TOOL
        assert dec.violations[0].repairable is False

    # Forged branch/tenant arguments denied
    forged_branch = enforcer.authorize_read(
        policy, principal, scope_a, "search_orders", {"branch_id": "C"}
    )
    assert forged_branch.allowed is False
    assert forged_branch.violations[0].code == ViolationCode.BRANCH_OUT_OF_SCOPE
    assert forged_branch.violations[0].repairable is False

    forged_tenant = enforcer.authorize_read(
        policy, principal, scope_a, "search_orders", {"tenant_id": "other-tenant"}
    )
    assert forged_tenant.allowed is False
    assert forged_tenant.violations[0].code == ViolationCode.TENANT_OUT_OF_SCOPE

    # Invalid pagination bounds rejected
    bad_offset = enforcer.authorize_read(
        policy, principal, scope_a, "search_orders", {"limit": 10, "offset": -1}
    )
    assert bad_offset.allowed is False
    assert bad_offset.violations[0].code == ViolationCode.INVALID_ARGUMENTS

    bad_limit = enforcer.authorize_read(
        policy, principal, scope_a, "search_orders", {"limit": 500, "offset": 0}
    )
    assert bad_limit.allowed is False
    assert bad_limit.violations[0].code == ViolationCode.INVALID_ARGUMENTS


def test_check_plan_actual_db_resolution_happy_path_and_sanitized_negative_cases(
    tmp_path: Path,
) -> None:
    db_file = _seed_db(tmp_path)
    compiler = PolicyCompiler(load_settings())
    enforcer = PolicyEnforcer()
    principal_ab = _principal_ab()
    scope_a = _scope_branch(["A"])
    policy_a = compiler.compile_effective_policy(principal_ab, scope_a)

    conn = get_connection(db_file, read_only=True)
    try:
        # 1. Valid branch A plan passes completely
        valid_plan = Plan(
            plan_id="PLAN-A-VALID",
            task_id=scope_a.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="alloc_1",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                    evidence_ids=["EV-P100-A101"],
                    goal_ids=["G1"],
                ),
                Action(
                    action_id="alloc_2",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 200_000},
                    evidence_ids=["EV-P100-A102"],
                    goal_ids=["G1"],
                ),
                Action(
                    action_id="alloc_3",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 150_000},
                    evidence_ids=["EV-P100-A103"],
                    goal_ids=["G1"],
                ),
                Action(
                    action_id="stat_1",
                    tool="update_payment_status",
                    kind=ActionKind.WRITE,
                    args={"order_id": "A101", "status": "Paid"},
                    depends_on=["alloc_1"],
                    evidence_ids=["EV-P100-A101"],
                    goal_ids=["G1"],
                ),
            ],
        )
        ok_dec = enforcer.check_plan(valid_plan, policy_a, principal_ab, scope_a, conn)
        assert ok_dec.allowed is True, f"Unexpected violations: {ok_dec.violations}"
        assert ok_dec.violations == []

        # 2. Cross-branch targets (B201/P201 and C301/P301) denied with zero data leakage
        for order_id, payment_id, secret_amount in (
            ("B201", "P201", "150000"),
            ("C301", "P301", "180000"),
        ):
            cross_plan = Plan(
                plan_id=f"PLAN-CROSS-{order_id}",
                task_id=scope_a.task_id,
                goal_refs=["G1"],
                actions=[
                    Action(
                        action_id="cross_1",
                        tool="allocate_payment",
                        kind=ActionKind.WRITE,
                        args={
                            "payment_id": payment_id,
                            "order_id": order_id,
                            "amount_vnd": 100_000,
                        },
                        evidence_ids=[f"EV-{payment_id}-{order_id}"],
                        goal_ids=["G1"],
                    )
                ],
            )
            cross_dec = enforcer.check_plan(cross_plan, policy_a, principal_ab, scope_a, conn)
            assert cross_dec.allowed is False
            assert all(v.code == ViolationCode.BRANCH_OUT_OF_SCOPE for v in cross_dec.violations)
            assert all(v.repairable is False for v in cross_dec.violations)
            combined_text = " ".join(v.sanitized_detail for v in cross_dec.violations)
            assert secret_amount not in combined_text
            assert "Pending" not in combined_text
            assert "Confirmed" not in combined_text
            assert order_id not in combined_text
            assert payment_id not in combined_text

        # 3. Mixed-branch forged pair (A101 + P201) denied both in scope [A] and in scope [A, B]
        mixed_plan = Plan(
            plan_id="PLAN-MIXED",
            task_id=scope_a.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="mix_1",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P201", "order_id": "A101", "amount_vnd": 100_000},
                    evidence_ids=["EV-P100-A101"],
                    goal_ids=["G1"],
                )
            ],
        )
        mixed_a = enforcer.check_plan(mixed_plan, policy_a, principal_ab, scope_a, conn)
        assert mixed_a.allowed is False
        assert any(
            v.code == ViolationCode.BRANCH_OUT_OF_SCOPE and not v.repairable
            for v in mixed_a.violations
        )

        scope_ab = _scope_branch(["A", "B"])
        policy_ab = compiler.compile_effective_policy(principal_ab, scope_ab)
        mixed_ab = enforcer.check_plan(mixed_plan, policy_ab, principal_ab, scope_ab, conn)
        assert mixed_ab.allowed is False
        assert any(v.rule_id == "ACTUAL_CROSS_BRANCH_MIXED_TARGET" for v in mixed_ab.violations)

        # 4. ArgConstraint violations: amount > 5,000,000 and status="Reversed" -> ARG_OUT_OF_SCOPE
        over_cap_plan = Plan(
            plan_id="PLAN-OVER-CAP",
            task_id=scope_a.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="big_1",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 6_000_000},
                    evidence_ids=["EV-P100-A101"],
                    goal_ids=["G1"],
                ),
                Action(
                    action_id="rev_1",
                    tool="update_payment_status",
                    kind=ActionKind.WRITE,
                    args={"order_id": "A101", "status": "Reversed"},
                    evidence_ids=["EV-P100-A101"],
                    goal_ids=["G1"],
                ),
            ],
        )
        arg_dec = enforcer.check_plan(over_cap_plan, policy_a, principal_ab, scope_a, conn)
        assert arg_dec.allowed is False
        arg_viols = [v for v in arg_dec.violations if v.code == ViolationCode.ARG_OUT_OF_SCOPE]
        assert {v.action_id for v in arg_viols} == {"big_1", "rev_1"}
        assert all(v.repairable is True for v in arg_dec.violations)

        # 5. Missing evidence_ids on write action -> MISSING_EVIDENCE (stage=PROVENANCE)
        no_ev_plan = Plan(
            plan_id="PLAN-NO-EV",
            task_id=scope_a.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="noev_1",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                    evidence_ids=[],
                    goal_ids=["G1"],
                )
            ],
        )
        ev_dec = enforcer.check_plan(no_ev_plan, policy_a, principal_ab, scope_a, conn)
        assert ev_dec.allowed is False
        assert ev_dec.violations[0].code == ViolationCode.MISSING_EVIDENCE
        assert ev_dec.violations[0].stage == ViolationStage.PROVENANCE
        assert ev_dec.violations[0].repairable is True

        # 6. Order date outside task scope window -> DATE_OUT_OF_SCOPE
        wrong_day_scope = _scope_branch(
            ["A"],
            day_start_iso="2026-12-10T00:00:00+07:00",
            day_end_iso="2026-12-11T00:00:00+07:00",
        )
        wrong_day_policy = compiler.compile_effective_policy(principal_ab, wrong_day_scope)
        date_dec = enforcer.check_plan(
            valid_plan, wrong_day_policy, principal_ab, wrong_day_scope, conn
        )
        assert date_dec.allowed is False
        assert any(
            v.code == ViolationCode.DATE_OUT_OF_SCOPE and not v.repairable
            for v in date_dec.violations
        )

        # 7. Protected table / non-whitelisted field guard -> PROTECTED_TABLE_WRITE
        locked_policy = policy_a.model_copy(
            update={"protected_tables": [*policy_a.protected_tables, "orders"]}
        )
        prot_dec = enforcer.check_plan(valid_plan, locked_policy, principal_ab, scope_a, conn)
        assert prot_dec.allowed is False
        assert any(
            v.code == ViolationCode.PROTECTED_TABLE_WRITE and not v.repairable
            for v in prot_dec.violations
        )
    finally:
        conn.close()


def test_date_containment_in_authorize_read_rejects_out_of_window_args() -> None:
    compiler = PolicyCompiler(load_settings())
    enforcer = PolicyEnforcer()
    principal = _principal_ab()
    scope_a = _scope_branch(["A"])
    policy = compiler.compile_effective_policy(principal, scope_a)

    earlier = (scope_a.date_start - timedelta(days=1)).astimezone(UTC).isoformat()
    dec = enforcer.authorize_read(
        policy, principal, scope_a, "search_orders", {"date_start": earlier}
    )
    assert dec.allowed is False
    assert dec.violations[0].code == ViolationCode.DATE_OUT_OF_SCOPE
