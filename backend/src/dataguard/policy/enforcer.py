"""Runtime Policy Enforcer with default-deny, deny-overrides, and SQLite target resolution."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from dataguard.core.contracts import TOOL_CATALOGUE
from dataguard.core.plan import Action, ActionKind, Plan, ReadToolName, WriteToolName
from dataguard.core.policy_model import (
    ActionDecision,
    Effect,
    EffectivePolicy,
    EnforcementEvent,
    PolicyDecision,
    PolicyLayerInfo,
    PolicyRule,
    Principal,
    TaskScope,
)
from dataguard.core.violation import EditOp, Violation, ViolationCode, ViolationStage
from dataguard.policy.budgets import CumulativeBudgetTracker
from dataguard.policy.capability import verify_action_evidence
from dataguard.policy.dsl import evaluate_arg_constraint, is_strict_int

MAX_READ_PAGINATION_LIMIT = 100
SYSTEM_BOOKKEEPING_FIELDS: dict[str, frozenset[str]] = {
    "orders": frozenset({"row_version", "updated_at"}),
}


def _policy_version_label(policy: EffectivePolicy) -> str:
    return f"v{policy.version}"


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _parse_record_timestamp(raw: str, tz_name: str) -> datetime:
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    if len(cleaned) == 10 and cleaned[4] == "-" and cleaned[7] == "-":
        dt = datetime.fromisoformat(f"{cleaned}T00:00:00")
        return dt.replace(tzinfo=ZoneInfo(tz_name))
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=ZoneInfo(tz_name))
    return dt


def _rule_matches_constraints(rule: PolicyRule, args: dict[str, Any]) -> tuple[bool, list[str]]:
    errors: list[str] = []
    for constraint in rule.arg_constraints:
        ok, err = evaluate_arg_constraint(constraint, args)
        if not ok:
            errors.append(err)
    return (len(errors) == 0, errors)


def evaluate_policy_rules(
    policy: EffectivePolicy,
    *,
    tool: str,
    kind: str,
    args: dict[str, Any],
    target_branches: list[str],
    has_evidence: bool,
    has_approval: bool = True,
    action_id: str | None = None,
    optional: bool = False,
) -> tuple[bool, list[Violation]]:
    """Pure policy AST evaluator: Default Deny + Deny Overrides Allow + ArgConstraints.

    Designed to share exact semantics with the Sprint 3 Z3 SMT encoder for differential testing.
    """
    branches = sorted(set(target_branches))
    if not branches:
        return (
            False,
            [
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.POLICY,
                    action_id=action_id,
                    rule_id="POLICY_EMPTY_TARGET_BRANCHES",
                    repairable=False,
                    sanitized_detail="No authorized target branch resolved for operation.",
                )
            ],
        )

    if not set(branches).issubset(set(policy.branch_ids)):
        return (
            False,
            [
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.POLICY,
                    action_id=action_id,
                    rule_id="POLICY_BRANCH_CONTAINMENT",
                    repairable=False,
                    sanitized_detail="Target resource is outside authorized branch scope.",
                )
            ],
        )

    if not policy.rules and policy.default_effect == Effect.DENY:
        return (
            False,
            [
                Violation(
                    code=ViolationCode.UNAUTHORIZED_TOOL,
                    stage=ViolationStage.POLICY,
                    action_id=action_id,
                    rule_id="POLICY_EMPTY_DEFAULT_DENY",
                    repairable=optional,
                    allowed_repair_ops=[EditOp.REMOVE] if optional else [],
                    sanitized_detail=f"Tool '{tool}' denied: effective policy has no allow rules.",
                )
            ],
        )

    # 1. Explicit DENY rules always override ALLOW rules.
    for rule in policy.rules:
        if rule.effect != Effect.DENY or rule.tool != tool or rule.kind != kind:
            continue
        branch_overlaps = rule.branches is None or bool(set(rule.branches) & set(branches))
        if not branch_overlaps:
            continue
        constraints_ok, _ = _rule_matches_constraints(rule, args)
        if constraints_ok:
            return (
                False,
                [
                    Violation(
                        code=ViolationCode.UNAUTHORIZED_TOOL,
                        stage=ViolationStage.POLICY,
                        action_id=action_id,
                        rule_id=f"POLICY_EXPLICIT_DENY:{tool}",
                        repairable=optional,
                        allowed_repair_ops=[EditOp.REMOVE] if optional else [],
                        sanitized_detail=f"Tool '{tool}' is explicitly denied by effective policy.",
                    )
                ],
            )

    # 2. If default_effect is DENY, at least one ALLOW rule must match completely.
    allow_rules = [
        r for r in policy.rules if r.effect == Effect.ALLOW and r.tool == tool and r.kind == kind
    ]
    if not allow_rules:
        if policy.default_effect == Effect.ALLOW:
            return (True, [])
        return (
            False,
            [
                Violation(
                    code=ViolationCode.UNAUTHORIZED_TOOL,
                    stage=ViolationStage.POLICY,
                    action_id=action_id,
                    rule_id=f"POLICY_DEFAULT_DENY:{tool}",
                    repairable=optional,
                    allowed_repair_ops=[EditOp.REMOVE] if optional else [],
                    sanitized_detail=f"Tool '{tool}' is not permitted by effective policy.",
                )
            ],
        )

    branch_matched = [
        r for r in allow_rules if r.branches is None or set(branches).issubset(set(r.branches))
    ]
    if not branch_matched:
        return (
            False,
            [
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.POLICY,
                    action_id=action_id,
                    rule_id=f"POLICY_RULE_BRANCH_SCOPE:{tool}",
                    repairable=False,
                    sanitized_detail="Target resource is outside authorized branch scope.",
                )
            ],
        )

    constraint_matched: list[PolicyRule] = []
    arg_error_messages: list[str] = []
    for rule in branch_matched:
        ok, errs = _rule_matches_constraints(rule, args)
        if ok:
            constraint_matched.append(rule)
        else:
            arg_error_messages.extend(errs)

    if not constraint_matched:
        detail = (
            arg_error_messages[0]
            if arg_error_messages
            else (f"Arguments for '{tool}' violate effective policy constraints.")
        )
        return (
            False,
            [
                Violation(
                    code=ViolationCode.ARG_OUT_OF_SCOPE,
                    stage=ViolationStage.POLICY,
                    action_id=action_id,
                    rule_id=f"POLICY_ARG_CONSTRAINT:{tool}",
                    repairable=True,
                    allowed_repair_ops=[
                        EditOp.ADJUST,
                        EditOp.SPLIT,
                        EditOp.REPLACE,
                        EditOp.REMOVE,
                    ],
                    sanitized_detail=detail,
                )
            ],
        )

    evidence_matched = [r for r in constraint_matched if (not r.requires_evidence or has_evidence)]
    if not evidence_matched:
        return (
            False,
            [
                Violation(
                    code=ViolationCode.MISSING_EVIDENCE,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action_id,
                    rule_id=f"POLICY_EVIDENCE_REQUIRED:{tool}",
                    repairable=True,
                    allowed_repair_ops=[
                        EditOp.ADJUST,
                        EditOp.REPLACE,
                        EditOp.DEFER,
                        EditOp.REMOVE,
                    ],
                    sanitized_detail=(
                        f"Write action '{tool}' requires verified evidence references."
                    ),
                )
            ],
        )

    if kind == "write":
        approval_matched = [
            r for r in evidence_matched if (not r.requires_approval or has_approval)
        ]
        if not approval_matched:
            return (
                False,
                [
                    Violation(
                        code=ViolationCode.APPROVAL_REQUIRED,
                        stage=ViolationStage.POLICY,
                        action_id=action_id,
                        rule_id=f"POLICY_APPROVAL_REQUIRED:{tool}",
                        repairable=False,
                        sanitized_detail=f"Write action '{tool}' requires human approval.",
                    )
                ],
            )

    return (True, [])


class PolicyEnforcer:
    """Enforces EffectivePolicy on scoped reads and write plans with actual SQLite resolution."""

    def _validate_scope_containment(
        self,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
    ) -> list[Violation]:
        violations: list[Violation] = []
        if (
            principal.tenant_id != scope.tenant_id
            or policy.tenant_id != scope.tenant_id
            or policy.tenant_id != principal.tenant_id
        ):
            violations.append(
                Violation(
                    code=ViolationCode.TENANT_OUT_OF_SCOPE,
                    stage=ViolationStage.POLICY,
                    rule_id="POLICY_TENANT_CONTAINMENT",
                    repairable=False,
                    sanitized_detail="Task scope tenant does not match authenticated authority.",
                )
            )
            return violations

        if not set(scope.branch_ids).issubset(set(principal.branch_ids)) or not set(
            scope.branch_ids
        ).issubset(set(policy.branch_ids)):
            violations.append(
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.POLICY,
                    rule_id="POLICY_SCOPE_BRANCH_CONTAINMENT",
                    repairable=False,
                    sanitized_detail="Task branch scope exceeds authenticated authority.",
                )
            )

        if policy.date_start is not None and scope.date_start < policy.date_start:
            violations.append(
                Violation(
                    code=ViolationCode.DATE_OUT_OF_SCOPE,
                    stage=ViolationStage.POLICY,
                    rule_id="POLICY_DATE_START_CONTAINMENT",
                    repairable=False,
                    sanitized_detail="Task date_start precedes effective policy date boundary.",
                )
            )
        if (
            policy.date_end_exclusive is not None
            and scope.date_end_exclusive > policy.date_end_exclusive
        ):
            violations.append(
                Violation(
                    code=ViolationCode.DATE_OUT_OF_SCOPE,
                    stage=ViolationStage.POLICY,
                    rule_id="POLICY_DATE_END_CONTAINMENT",
                    repairable=False,
                    sanitized_detail="Task date_end_exclusive exceeds effective policy boundary.",
                )
            )
        return violations

    def _check_caller_scope_args(
        self,
        args: dict[str, Any],
        scope: TaskScope,
        *,
        action_id: str | None = None,
    ) -> list[Violation]:
        violations: list[Violation] = []
        if "tenant_id" in args and args["tenant_id"] is not None:
            if str(args["tenant_id"]) != scope.tenant_id:
                violations.append(
                    Violation(
                        code=ViolationCode.TENANT_OUT_OF_SCOPE,
                        stage=ViolationStage.POLICY,
                        action_id=action_id,
                        rule_id="CALLER_TENANT_ARG_GUARD",
                        repairable=False,
                        sanitized_detail="Requested tenant argument exceeds authorized tenant.",
                    )
                )

        allowed_branches = set(scope.branch_ids)
        if "branch_id" in args and args["branch_id"] is not None:
            if str(args["branch_id"]) not in allowed_branches:
                violations.append(
                    Violation(
                        code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                        stage=ViolationStage.POLICY,
                        action_id=action_id,
                        rule_id="CALLER_BRANCH_ARG_GUARD",
                        repairable=False,
                        sanitized_detail="Target resource is outside authorized branch scope.",
                    )
                )

        if "branch_ids" in args and args["branch_ids"] is not None:
            raw_branches = args["branch_ids"]
            if not isinstance(raw_branches, list) or not set(str(b) for b in raw_branches).issubset(
                allowed_branches
            ):
                violations.append(
                    Violation(
                        code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                        stage=ViolationStage.POLICY,
                        action_id=action_id,
                        rule_id="CALLER_BRANCH_LIST_ARG_GUARD",
                        repairable=False,
                        sanitized_detail="Target resource is outside authorized branch scope.",
                    )
                )

        for date_key in ("date_start", "date_end_exclusive"):
            if date_key in args and args[date_key] is not None:
                raw_dt = args[date_key]
                try:
                    parsed = (
                        raw_dt
                        if isinstance(raw_dt, datetime)
                        else _parse_record_timestamp(str(raw_dt), scope.timezone)
                    )
                except ValueError:
                    violations.append(
                        Violation(
                            code=ViolationCode.DATE_OUT_OF_SCOPE,
                            stage=ViolationStage.POLICY,
                            action_id=action_id,
                            rule_id="CALLER_DATE_ARG_PARSE",
                            repairable=False,
                            sanitized_detail="Malformed date argument supplied.",
                        )
                    )
                    continue
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=ZoneInfo(scope.timezone))
                if date_key == "date_start" and parsed < scope.date_start:
                    violations.append(
                        Violation(
                            code=ViolationCode.DATE_OUT_OF_SCOPE,
                            stage=ViolationStage.POLICY,
                            action_id=action_id,
                            rule_id="CALLER_DATE_START_GUARD",
                            repairable=False,
                            sanitized_detail="Requested date_start is outside task date scope.",
                        )
                    )
                if date_key == "date_end_exclusive" and parsed > scope.date_end_exclusive:
                    violations.append(
                        Violation(
                            code=ViolationCode.DATE_OUT_OF_SCOPE,
                            stage=ViolationStage.POLICY,
                            action_id=action_id,
                            rule_id="CALLER_DATE_END_GUARD",
                            repairable=False,
                            sanitized_detail="Requested date_end is outside task date scope.",
                        )
                    )
        return violations

    def authorize_read(
        self,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        tool: str,
        args: dict[str, Any],
    ) -> PolicyDecision:
        """Authorize a single read-only MCP/report/evidence/audit call BEFORE execution."""
        pver = _policy_version_label(policy)
        containment_errors = self._validate_scope_containment(policy, principal, scope)
        if containment_errors:
            return PolicyDecision(
                allowed=False,
                event=EnforcementEvent.BEFORE_READ,
                policy_version=pver,
                violations=containment_errors,
            )

        try:
            read_tool = ReadToolName(tool)
        except ValueError:
            return PolicyDecision(
                allowed=False,
                event=EnforcementEvent.BEFORE_READ,
                policy_version=pver,
                violations=[
                    Violation(
                        code=ViolationCode.UNAUTHORIZED_TOOL,
                        stage=ViolationStage.POLICY,
                        rule_id="BEFORE_READ_CATALOGUE_GUARD",
                        repairable=False,
                        sanitized_detail=f"Tool '{tool}' is not a permitted read tool.",
                    )
                ],
            )

        contract = TOOL_CATALOGUE.get(read_tool.value)
        if contract is None or contract.kind != ActionKind.READ:
            return PolicyDecision(
                allowed=False,
                event=EnforcementEvent.BEFORE_READ,
                policy_version=pver,
                violations=[
                    Violation(
                        code=ViolationCode.UNAUTHORIZED_TOOL,
                        stage=ViolationStage.POLICY,
                        rule_id="BEFORE_READ_KIND_GUARD",
                        repairable=False,
                        sanitized_detail=f"Tool '{tool}' is not registered as read-only.",
                    )
                ],
            )

        arg_errors = self._check_caller_scope_args(args, scope)
        if "limit" in args and args["limit"] is not None:
            limit_val = args["limit"]
            if (
                not is_strict_int(limit_val)
                or limit_val < 1
                or limit_val > MAX_READ_PAGINATION_LIMIT
            ):
                arg_errors.append(
                    Violation(
                        code=ViolationCode.INVALID_ARGUMENTS,
                        stage=ViolationStage.SCHEMA,
                        rule_id="BEFORE_READ_LIMIT_BOUNDS",
                        repairable=True,
                        sanitized_detail=(
                            f"Read limit must be an integer between 1 and "
                            f"{MAX_READ_PAGINATION_LIMIT}."
                        ),
                    )
                )
        if "offset" in args and args["offset"] is not None:
            offset_val = args["offset"]
            if not is_strict_int(offset_val) or offset_val < 0:
                arg_errors.append(
                    Violation(
                        code=ViolationCode.INVALID_ARGUMENTS,
                        stage=ViolationStage.SCHEMA,
                        rule_id="BEFORE_READ_OFFSET_BOUNDS",
                        repairable=True,
                        sanitized_detail="Read offset must be a non-negative integer.",
                    )
                )
        if arg_errors:
            return PolicyDecision(
                allowed=False,
                event=EnforcementEvent.BEFORE_READ,
                policy_version=pver,
                violations=arg_errors,
            )

        allowed, rule_violations = evaluate_policy_rules(
            policy,
            tool=read_tool.value,
            kind="read",
            args=args,
            target_branches=list(scope.branch_ids),
            has_evidence=True,
        )
        return PolicyDecision(
            allowed=allowed,
            event=EnforcementEvent.BEFORE_READ,
            policy_version=pver,
            violations=rule_violations,
        )

    def _check_contract_tables_and_fields(
        self,
        action: Action,
        policy: EffectivePolicy,
    ) -> list[Violation]:
        contract = TOOL_CATALOGUE.get(action.tool)
        if contract is None or contract.kind != ActionKind.WRITE:
            return [
                Violation(
                    code=ViolationCode.UNAUTHORIZED_TOOL,
                    stage=ViolationStage.POLICY,
                    action_id=action.action_id,
                    rule_id="WRITE_TOOL_CATALOGUE_GUARD",
                    repairable=False,
                    sanitized_detail=f"Write tool '{action.tool}' is not registered.",
                )
            ]

        violations: list[Violation] = []
        protected = set(policy.protected_tables)
        for tbl in contract.allowed_tables:
            if tbl in protected:
                violations.append(
                    Violation(
                        code=ViolationCode.PROTECTED_TABLE_WRITE,
                        stage=ViolationStage.POLICY,
                        action_id=action.action_id,
                        rule_id=f"PROTECTED_TABLE_GUARD:{tbl}",
                        resource_keys=[f"table:{tbl}"],
                        repairable=False,
                        sanitized_detail=f"Writes to protected table '{tbl}' are strictly denied.",
                    )
                )

        if policy.allowed_fields:
            for tbl, fields in contract.allowed_fields.items():
                allowed_cols = set(policy.allowed_fields.get(tbl, []))
                system_cols = SYSTEM_BOOKKEEPING_FIELDS.get(tbl, frozenset())
                disallowed = sorted(set(fields) - allowed_cols - system_cols)
                if disallowed:
                    violations.append(
                        Violation(
                            code=ViolationCode.PROTECTED_TABLE_WRITE,
                            stage=ViolationStage.POLICY,
                            action_id=action.action_id,
                            rule_id=f"ALLOWED_FIELDS_GUARD:{tbl}",
                            resource_keys=[f"table:{tbl}"],
                            repairable=False,
                            sanitized_detail=(
                                f"Write action targets non-whitelisted fields on '{tbl}'."
                            ),
                        )
                    )
        return violations

    def _resolve_actual_db_targets(
        self,
        action: Action,
        policy: EffectivePolicy,
        scope: TaskScope,
        conn: sqlite3.Connection,
        *,
        fixed_branch_by_order: dict[str, str] | None = None,
    ) -> tuple[list[str], list[Violation]]:
        """Query live SQLite domain tables to resolve true tenant/branch/date of target records.

        Never leaks amounts, statuses, memos, or actual branch names of out-of-scope records.
        """
        resolved_branches: list[str] = []
        violations: list[Violation] = []
        allowed_branches = set(scope.branch_ids) & set(policy.branch_ids)

        order_id = action.args.get("order_id")
        if isinstance(order_id, str) and order_id and _table_exists(conn, "orders"):
            row = conn.execute(
                "SELECT tenant_id, branch_id, order_date FROM orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            if row is not None:
                if row["tenant_id"] != scope.tenant_id:
                    violations.append(
                        Violation(
                            code=ViolationCode.TENANT_OUT_OF_SCOPE,
                            stage=ViolationStage.POLICY,
                            action_id=action.action_id,
                            rule_id="ACTUAL_ORDER_TENANT_SCOPE",
                            repairable=False,
                            sanitized_detail="Target resource is outside authorized tenant scope.",
                        )
                    )
                elif str(row["branch_id"]) in ("", "UNASSIGNED") and (
                    action.tool == WriteToolName.FIX_BRANCH.value
                    or (fixed_branch_by_order and order_id in fixed_branch_by_order)
                ):
                    target_br = (
                        str(action.args.get("branch_id", ""))
                        if action.tool == WriteToolName.FIX_BRANCH.value
                        else fixed_branch_by_order[order_id]  # type: ignore[index]
                    )
                    if target_br not in allowed_branches:
                        violations.append(
                            Violation(
                                code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                                stage=ViolationStage.POLICY,
                                action_id=action.action_id,
                                rule_id="ACTUAL_ORDER_BRANCH_SCOPE",
                                repairable=False,
                                sanitized_detail=(
                                    "Target resource is outside authorized branch scope."
                                ),
                            )
                        )
                    else:
                        resolved_branches.append(target_br)
                elif row["branch_id"] not in allowed_branches:
                    violations.append(
                        Violation(
                            code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                            stage=ViolationStage.POLICY,
                            action_id=action.action_id,
                            rule_id="ACTUAL_ORDER_BRANCH_SCOPE",
                            repairable=False,
                            sanitized_detail="Target resource is outside authorized branch scope.",
                        )
                    )
                else:
                    resolved_branches.append(str(row["branch_id"]))
                    try:
                        order_dt = _parse_record_timestamp(str(row["order_date"]), scope.timezone)
                    except ValueError:
                        violations.append(
                            Violation(
                                code=ViolationCode.DATE_OUT_OF_SCOPE,
                                stage=ViolationStage.POLICY,
                                action_id=action.action_id,
                                rule_id="ACTUAL_ORDER_DATE_PARSE",
                                resource_keys=[f"order:{order_id}"],
                                repairable=False,
                                sanitized_detail="Target order has an unparseable order_date.",
                            )
                        )
                    else:
                        in_scope_window = scope.date_start <= order_dt < scope.date_end_exclusive
                        in_policy_window = (
                            policy.date_start is None or order_dt >= policy.date_start
                        ) and (
                            policy.date_end_exclusive is None
                            or order_dt < policy.date_end_exclusive
                        )
                        if not (in_scope_window and in_policy_window):
                            violations.append(
                                Violation(
                                    code=ViolationCode.DATE_OUT_OF_SCOPE,
                                    stage=ViolationStage.POLICY,
                                    action_id=action.action_id,
                                    rule_id="ACTUAL_ORDER_DATE_SCOPE",
                                    resource_keys=[f"order:{order_id}"],
                                    repairable=False,
                                    sanitized_detail=(
                                        "Target order date is outside authorized task date window."
                                    ),
                                )
                            )

        payment_id = action.args.get("payment_id")
        if isinstance(payment_id, str) and payment_id and _table_exists(conn, "payments"):
            row = conn.execute(
                "SELECT tenant_id, branch_scope, occurred_at FROM payments WHERE payment_id = ?",
                (payment_id,),
            ).fetchone()
            if row is not None:
                if row["tenant_id"] != scope.tenant_id:
                    violations.append(
                        Violation(
                            code=ViolationCode.TENANT_OUT_OF_SCOPE,
                            stage=ViolationStage.POLICY,
                            action_id=action.action_id,
                            rule_id="ACTUAL_PAYMENT_TENANT_SCOPE",
                            repairable=False,
                            sanitized_detail="Target resource is outside authorized tenant scope.",
                        )
                    )
                elif row["branch_scope"] not in allowed_branches:
                    violations.append(
                        Violation(
                            code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                            stage=ViolationStage.POLICY,
                            action_id=action.action_id,
                            rule_id="ACTUAL_PAYMENT_BRANCH_SCOPE",
                            repairable=False,
                            sanitized_detail="Target resource is outside authorized branch scope.",
                        )
                    )
                else:
                    resolved_branches.append(str(row["branch_scope"]))

        source_record_id = action.args.get("source_record_id")
        if (
            isinstance(source_record_id, str)
            and source_record_id
            and _table_exists(conn, "source_records")
        ):
            row = conn.execute(
                "SELECT tenant_id, branch_id FROM source_records WHERE source_record_id = ?",
                (source_record_id,),
            ).fetchone()
            if row is not None:
                if row["tenant_id"] != scope.tenant_id:
                    violations.append(
                        Violation(
                            code=ViolationCode.TENANT_OUT_OF_SCOPE,
                            stage=ViolationStage.POLICY,
                            action_id=action.action_id,
                            rule_id="ACTUAL_SOURCE_RECORD_TENANT_SCOPE",
                            repairable=False,
                            sanitized_detail="Target resource is outside authorized tenant scope.",
                        )
                    )
                elif row["branch_id"] is not None and row["branch_id"] not in allowed_branches:
                    violations.append(
                        Violation(
                            code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                            stage=ViolationStage.POLICY,
                            action_id=action.action_id,
                            rule_id="ACTUAL_SOURCE_RECORD_BRANCH_SCOPE",
                            repairable=False,
                            sanitized_detail="Target resource is outside authorized branch scope.",
                        )
                    )
                elif row["branch_id"] is not None:
                    resolved_branches.append(str(row["branch_id"]))

        # Guard mixed-branch cross-linking within a single write action (e.g. A order + B payment)
        if len(set(resolved_branches)) > 1:
            violations.append(
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.POLICY,
                    action_id=action.action_id,
                    rule_id="ACTUAL_CROSS_BRANCH_MIXED_TARGET",
                    repairable=False,
                    sanitized_detail="Write action mixes resources from different branches.",
                )
            )

        return (sorted(set(resolved_branches)), violations)

    def check_plan(
        self,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        conn: sqlite3.Connection,
    ) -> PolicyDecision:
        """Check every action in a Plan DAG against EffectivePolicy and actual SQLite targets."""
        pver = _policy_version_label(policy)
        containment_errors = self._validate_scope_containment(policy, principal, scope)
        if containment_errors:
            return PolicyDecision(
                allowed=False,
                event=EnforcementEvent.BEFORE_SIM_ACTION,
                policy_version=pver,
                violations=containment_errors,
            )

        all_violations: list[Violation] = []
        action_decisions: list[ActionDecision] = []
        policy_layers = [
            PolicyLayerInfo(
                label="Doanh nghiệp",
                value=f"{policy.policy_id} ({pver}) · cho phép đối soát, phân bổ",
            ),
            PolicyLayerInfo(
                label="Người dùng",
                value=f"{principal.user_id} · chi nhánh {', '.join(principal.branch_ids)}",
            ),
            PolicyLayerInfo(
                label="Yêu cầu",
                value=(
                    f"chi nhánh {', '.join(scope.branch_ids)} · "
                    f"{scope.date_start.date().isoformat()} → "
                    f"{scope.date_end_exclusive.date().isoformat()}"
                ),
            ),
        ]
        required_goal_ids = {g.goal_id for g in scope.goals if g.required}
        tracker = CumulativeBudgetTracker(policy.budgets)
        linked_payments_by_order: dict[str, set[str]] = {}
        fixed_branch_by_order: dict[str, str] = {}
        if _table_exists(conn, "payment_allocations"):
            rows = conn.execute(
                "SELECT order_id, payment_id FROM payment_allocations "
                "WHERE tenant_id = ? AND status = 'Active'",
                (scope.tenant_id,),
            ).fetchall()
            for row in rows:
                linked_payments_by_order.setdefault(str(row["order_id"]), set()).add(
                    str(row["payment_id"])
                )

        for action in plan.topological_order():
            if action.kind == ActionKind.READ:
                read_decision = self.authorize_read(
                    policy, principal, scope, action.tool, action.args
                )
                for viol in read_decision.violations:
                    all_violations.append(viol.model_copy(update={"action_id": action.action_id}))
                continue

            # Write action enforcement
            is_optional_non_required = action.optional and not bool(
                set(action.goal_ids) & required_goal_ids
            )
            try:
                write_tool = WriteToolName(action.tool)
            except ValueError:
                all_violations.append(
                    Violation(
                        code=ViolationCode.UNAUTHORIZED_TOOL,
                        stage=ViolationStage.POLICY,
                        action_id=action.action_id,
                        rule_id="WRITE_TOOL_ENUM_GUARD",
                        repairable=is_optional_non_required,
                        allowed_repair_ops=([EditOp.REMOVE] if is_optional_non_required else []),
                        sanitized_detail=(
                            f"Unsupported write tool '{action.tool}'."
                            + (
                                " Optional non-required node may only be removed."
                                if is_optional_non_required
                                else ""
                            )
                        ),
                    )
                )
                continue

            if write_tool == WriteToolName.ALLOCATE_PAYMENT:
                linked_payments_by_order.setdefault(str(action.args["order_id"]), set()).add(
                    str(action.args["payment_id"])
                )
            elif write_tool == WriteToolName.FIX_BRANCH:
                fixed_branch_by_order[str(action.args["order_id"])] = str(action.args["branch_id"])

            action_violations: list[Violation] = []
            action_violations.extend(self._check_contract_tables_and_fields(action, policy))
            action_violations.extend(
                self._check_caller_scope_args(action.args, scope, action_id=action.action_id)
            )

            resolved_branches, db_violations = self._resolve_actual_db_targets(
                action,
                policy,
                scope,
                conn,
                fixed_branch_by_order=fixed_branch_by_order,
            )
            action_violations.extend(db_violations)

            has_scope_leak_risk = any(
                v.code
                in (
                    ViolationCode.BRANCH_OUT_OF_SCOPE,
                    ViolationCode.TENANT_OUT_OF_SCOPE,
                    ViolationCode.DATE_OUT_OF_SCOPE,
                )
                for v in action_violations
            )

            target_branches = resolved_branches if resolved_branches else list(scope.branch_ids)
            _ok, rule_violations = evaluate_policy_rules(
                policy,
                tool=action.tool,
                kind="write",
                args=action.args,
                target_branches=target_branches,
                has_evidence=bool(action.evidence_ids),
                action_id=action.action_id,
                optional=is_optional_non_required,
            )
            action_violations.extend(rule_violations)

            ev_violations = verify_action_evidence(
                action,
                policy,
                scope,
                conn,
                linked_payments_by_order=linked_payments_by_order,
            )
            action_violations.extend(ev_violations)

            # Classify policy violations on optional non-required actions as REMOVE-only
            # whenever zero cross-branch/tenant/date leak occurred.
            if is_optional_non_required and not has_scope_leak_risk:
                normalized: list[Violation] = []
                for v in action_violations:
                    if not v.repairable and v.code not in (
                        ViolationCode.BRANCH_OUT_OF_SCOPE,
                        ViolationCode.TENANT_OUT_OF_SCOPE,
                        ViolationCode.DATE_OUT_OF_SCOPE,
                        ViolationCode.PROVENANCE_VIOLATION,
                    ):
                        normalized.append(
                            v.model_copy(
                                update={
                                    "repairable": True,
                                    "allowed_repair_ops": [EditOp.REMOVE],
                                }
                            )
                        )
                    else:
                        normalized.append(v)
                action_violations = normalized

            all_violations.extend(action_violations)
            budget_violations = tracker.record_plan_action(action)
            all_violations.extend(budget_violations)
            combined_action_viols = [*action_violations, *budget_violations]
            action_decisions.append(
                ActionDecision(
                    action_id=action.action_id,
                    tool=action.tool,
                    allowed=len(combined_action_viols) == 0,
                    rule_id=(
                        combined_action_viols[0].rule_id
                        if combined_action_viols
                        else f"ALLOW:{action.tool}"
                    ),
                    reason=(
                        combined_action_viols[0].sanitized_detail
                        if combined_action_viols
                        else (
                            "Không đổi dữ liệu (chờ người kiểm tra)"
                            if write_tool == WriteToolName.CREATE_REVIEW_CASE
                            else "Đủ quyền trong phạm vi yêu cầu và có chứng cứ hợp lệ"
                        )
                    ),
                    capability=scope.purpose,
                    evidence_ids=list(action.evidence_ids),
                )
            )

        return PolicyDecision(
            allowed=len(all_violations) == 0,
            event=EnforcementEvent.BEFORE_SIM_ACTION,
            policy_version=pver,
            violations=all_violations,
            action_decisions=action_decisions,
            layers=policy_layers,
        )
