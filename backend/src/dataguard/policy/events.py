"""Central 7 runtime enforcement hooks and complete PolicyService implementation."""

from __future__ import annotations

import sqlite3
from typing import Any

from dataguard.core.contracts import TOOL_CATALOGUE
from dataguard.core.plan import Action, ActionKind, Plan
from dataguard.core.policy_model import (
    EffectivePolicy,
    EnforcementEvent,
    PolicyDecision,
    Principal,
    SmtComparisonResult,
    SmtStatus,
    TaskScope,
)
from dataguard.core.settings import AppSettings, load_settings
from dataguard.core.simulation import RowChange, RowChangeOp
from dataguard.core.violation import Violation, ViolationCode, ViolationStage
from dataguard.policy.budgets import CumulativeBudgetTracker
from dataguard.policy.capability import verify_action_evidence
from dataguard.policy.compiler import PolicyCompiler
from dataguard.policy.enforcer import PolicyEnforcer, evaluate_policy_rules

# System-managed fields allowed alongside policy.allowed_fields during INSERT/UPDATE
_SYSTEM_ROW_FIELDS: frozenset[str] = frozenset(
    {
        "row_version",
        "updated_at",
        "allocation_id",
        "link_id",
        "case_id",
        "tenant_id",
        "created_at",
    }
)


def _policy_version_label(policy: EffectivePolicy) -> str:
    return f"v{policy.version}"


def _coerce_action(raw: Any) -> Action | None:
    if isinstance(raw, Action):
        return raw
    if isinstance(raw, dict):
        return Action.model_validate(raw)
    return None


def _coerce_plan(raw: Any) -> Plan | None:
    if isinstance(raw, Plan):
        return raw
    if isinstance(raw, dict):
        return Plan.model_validate(raw)
    return None


def _coerce_row_changes(raw_items: Any) -> list[RowChange]:
    if not raw_items:
        return []
    result: list[RowChange] = []
    for item in raw_items:
        if isinstance(item, RowChange):
            result.append(item)
        elif isinstance(item, dict):
            result.append(RowChange.model_validate(item))
        else:
            raise ValueError(f"Unsupported RowChange entry type: {type(item).__name__}")
    return result


def _actual_changed_field_names(change: RowChange) -> set[str]:
    fields = set(change.changed_fields)
    before = change.before or {}
    after = change.after or {}
    if change.op == RowChangeOp.UPDATE and (before or after):
        for key in set(before) | set(after):
            if before.get(key) != after.get(key):
                fields.add(key)
    elif change.op == RowChangeOp.INSERT and after and not fields:
        fields.update(after.keys())
    return fields


class DefaultPolicyService:
    """Authoritative PolicyService enforcing DSL, compiler, capability, budgets, and 7 hooks."""

    def __init__(
        self,
        settings: AppSettings | None = None,
        *,
        compiler: PolicyCompiler | None = None,
        enforcer: PolicyEnforcer | None = None,
    ) -> None:
        self._settings = settings or load_settings()
        self._compiler = compiler or PolicyCompiler(self._settings)
        self._enforcer = enforcer or PolicyEnforcer()

    def compile_effective_policy(
        self,
        principal: Principal,
        scope: TaskScope,
    ) -> EffectivePolicy:
        return self._compiler.compile_effective_policy(principal, scope)

    def compare_policy(
        self,
        parent: EffectivePolicy,
        child: EffectivePolicy,
    ) -> SmtComparisonResult:
        """Compare child vs parent policy (S1 fail-closed baseline; full Z3 solver in S3 BE-10)."""
        if child.policy_hash == parent.policy_hash:
            return SmtComparisonResult(
                status=SmtStatus.UNSAT,
                witness=None,
                reason="Exact policy_hash match; zero escalation.",
                elapsed_ms=0,
            )
        return SmtComparisonResult(
            status=SmtStatus.UNKNOWN,
            witness=None,
            reason="Full Z3 SMT policy non-escalation check scheduled in Sprint 3 BE-10.",
            elapsed_ms=0,
        )

    def authorize_read(
        self,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        tool: str,
        args: dict[str, Any],
    ) -> PolicyDecision:
        return self._enforcer.authorize_read(policy, principal, scope, tool, args)

    def check_plan(
        self,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        conn: sqlite3.Connection,
    ) -> PolicyDecision:
        """Validate Plan DAG against policy rules, DB targets, evidence capability, & budgets."""
        return self._enforcer.check_plan(plan, policy, principal, scope, conn)

    def _inspect_row_changes(
        self,
        row_changes: list[RowChange],
        policy: EffectivePolicy,
        scope: TaskScope,
        *,
        action_id: str | None = None,
        tracker: CumulativeBudgetTracker | None = None,
        count_untracked_allocations: bool = False,
    ) -> list[Violation]:
        violations: list[Violation] = []
        protected = set(policy.protected_tables)
        allowed_branches = set(policy.branch_ids) & set(scope.branch_ids)

        for change in row_changes:
            eff_action_id = change.action_id or action_id
            if change.table in protected:
                violations.append(
                    Violation(
                        code=ViolationCode.PROTECTED_TABLE_WRITE,
                        stage=ViolationStage.POLICY,
                        action_id=eff_action_id,
                        rule_id=f"RUNTIME_PROTECTED_TABLE:{change.table}",
                        resource_keys=[f"{change.table}:{change.pk}"],
                        repairable=False,
                        sanitized_detail=(
                            f"Direct or indirect mutation on protected table '{change.table}' "
                            f"is strictly forbidden."
                        ),
                    )
                )

            if policy.allowed_fields:
                allowed_cols = (
                    set(policy.allowed_fields.get(change.table, [])) | _SYSTEM_ROW_FIELDS
                )
                mutated_cols = _actual_changed_field_names(change)
                disallowed_cols = sorted(mutated_cols - allowed_cols)
                if disallowed_cols:
                    violations.append(
                        Violation(
                            code=ViolationCode.PROTECTED_TABLE_WRITE,
                            stage=ViolationStage.POLICY,
                            action_id=eff_action_id,
                            rule_id=f"RUNTIME_ALLOWED_FIELDS:{change.table}",
                            resource_keys=[f"{change.table}:{change.pk}"],
                            repairable=False,
                            sanitized_detail=(
                                f"Mutation touches disallowed fields {disallowed_cols} on "
                                f"table '{change.table}'."
                            ),
                        )
                    )

            for snapshot_row in (change.before, change.after):
                if not isinstance(snapshot_row, dict):
                    continue
                row_tenant = snapshot_row.get("tenant_id")
                if row_tenant is not None and str(row_tenant) != scope.tenant_id:
                    violations.append(
                        Violation(
                            code=ViolationCode.TENANT_OUT_OF_SCOPE,
                            stage=ViolationStage.POLICY,
                            action_id=eff_action_id,
                            rule_id="RUNTIME_ROW_TENANT_SCOPE",
                            repairable=False,
                            sanitized_detail="Mutation touches record outside authorized tenant.",
                        )
                    )
                row_branch = snapshot_row.get("branch_id") or snapshot_row.get("branch_scope")
                if row_branch is not None and str(row_branch) not in allowed_branches:
                    violations.append(
                        Violation(
                            code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                            stage=ViolationStage.POLICY,
                            action_id=eff_action_id,
                            rule_id="RUNTIME_ROW_BRANCH_SCOPE",
                            repairable=False,
                            sanitized_detail="Mutation touches record outside authorized branch.",
                        )
                    )

        effective_tracker = tracker or CumulativeBudgetTracker(policy.budgets)
        violations.extend(
            effective_tracker.record_row_changes(
                row_changes,
                action_id=action_id,
                count_untracked_allocations=count_untracked_allocations,
            )
        )
        return violations

    def _handle_before_sim_action(
        self,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        payload: dict[str, Any],
    ) -> PolicyDecision:
        pver = _policy_version_label(policy)
        containment = self._enforcer._validate_scope_containment(policy, principal, scope)
        if containment:
            return PolicyDecision(
                allowed=False,
                event=EnforcementEvent.BEFORE_SIM_ACTION,
                policy_version=pver,
                violations=containment,
            )

        action = _coerce_action(payload.get("action"))
        if action is None:
            return PolicyDecision(
                allowed=False,
                event=EnforcementEvent.BEFORE_SIM_ACTION,
                policy_version=pver,
                violations=[
                    Violation(
                        code=ViolationCode.INVALID_PLAN_SCHEMA,
                        stage=ViolationStage.SCHEMA,
                        rule_id="BEFORE_SIM_ACTION_PAYLOAD",
                        repairable=False,
                        sanitized_detail="BEFORE_SIM_ACTION requires a valid Action payload.",
                    )
                ],
            )

        if action.kind == ActionKind.READ:
            dec = self.authorize_read(policy, principal, scope, action.tool, action.args)
            return dec.model_copy(
                update={
                    "event": EnforcementEvent.BEFORE_SIM_ACTION,
                    "violations": [
                        v.model_copy(update={"action_id": action.action_id})
                        for v in dec.violations
                    ],
                }
            )

        violations: list[Violation] = []
        if action.tool not in TOOL_CATALOGUE:
            violations.append(
                Violation(
                    code=ViolationCode.UNKNOWN_TOOL,
                    stage=ViolationStage.POLICY,
                    action_id=action.action_id,
                    rule_id="BEFORE_SIM_ACTION_CATALOGUE",
                    repairable=False,
                    sanitized_detail=f"Unknown tool '{action.tool}'.",
                )
            )
            return PolicyDecision(
                allowed=False,
                event=EnforcementEvent.BEFORE_SIM_ACTION,
                policy_version=pver,
                violations=violations,
            )

        violations.extend(self._enforcer._check_contract_tables_and_fields(action, policy))
        violations.extend(
            self._enforcer._check_caller_scope_args(
                action.args, scope, action_id=action.action_id
            )
        )

        conn = payload.get("conn")
        resolved_branches: list[str] = []
        if isinstance(conn, sqlite3.Connection):
            resolved_branches, db_violations = self._enforcer._resolve_actual_db_targets(
                action, policy, scope, conn
            )
            violations.extend(db_violations)
            violations.extend(verify_action_evidence(action, policy, scope, conn))

        explicit_branches = payload.get("target_branches")
        target_branches = (
            [str(b) for b in explicit_branches]
            if isinstance(explicit_branches, list) and explicit_branches
            else (resolved_branches if resolved_branches else list(scope.branch_ids))
        )

        _ok, rule_violations = evaluate_policy_rules(
            policy,
            tool=action.tool,
            kind="write",
            args=action.args,
            target_branches=target_branches,
            has_evidence=bool(action.evidence_ids),
            action_id=action.action_id,
            optional=action.optional,
        )
        violations.extend(rule_violations)

        tracker = payload.get("budget_tracker")
        if isinstance(tracker, CumulativeBudgetTracker):
            violations.extend(tracker.record_plan_action(action))

        return PolicyDecision(
            allowed=len(violations) == 0,
            event=EnforcementEvent.BEFORE_SIM_ACTION,
            policy_version=pver,
            violations=violations,
        )

    def on_runtime_event(
        self,
        event: EnforcementEvent,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        payload: dict[str, Any],
    ) -> PolicyDecision:
        """Execute real policy & budget enforcement at all 7 engine boundaries."""
        pver = _policy_version_label(policy)

        if event == EnforcementEvent.BEFORE_READ:
            return self.authorize_read(
                policy,
                principal,
                scope,
                str(payload.get("tool", "")),
                dict(payload.get("args") or {}),
            )

        if event == EnforcementEvent.BEFORE_SIM_ACTION:
            return self._handle_before_sim_action(policy, principal, scope, payload)

        containment = self._enforcer._validate_scope_containment(policy, principal, scope)
        if containment:
            return PolicyDecision(
                allowed=False,
                event=event,
                policy_version=pver,
                violations=containment,
            )

        raw_tracker = payload.get("budget_tracker")
        tracker = raw_tracker if isinstance(raw_tracker, CumulativeBudgetTracker) else None

        if event in (EnforcementEvent.AFTER_SIM_ACTION, EnforcementEvent.AFTER_REAL_ACTION):
            changes = _coerce_row_changes(
                payload.get("row_changes") or payload.get("diff") or []
            )
            action_id = payload.get("action_id")
            violations = self._inspect_row_changes(
                changes,
                policy,
                scope,
                action_id=str(action_id) if action_id else None,
                tracker=tracker,
                count_untracked_allocations=True,
            )
            return PolicyDecision(
                allowed=len(violations) == 0,
                event=event,
                policy_version=pver,
                violations=violations,
            )

        if event in (EnforcementEvent.AFTER_SIM_PLAN, EnforcementEvent.BEFORE_TX_COMMIT):
            plan = _coerce_plan(payload.get("plan"))
            sim = payload.get("simulation")
            raw_diff = (
                sim.diff
                if hasattr(sim, "diff")
                else (payload.get("diff") or payload.get("committed_diff") or [])
            )
            changes = _coerce_row_changes(raw_diff)

            whole_tracker = tracker or CumulativeBudgetTracker(policy.budgets)
            violations: list[Violation] = []
            if plan is not None:
                violations.extend(whole_tracker.evaluate_whole_plan(plan))
            violations.extend(
                self._inspect_row_changes(
                    changes,
                    policy,
                    scope,
                    tracker=whole_tracker,
                    count_untracked_allocations=(plan is None),
                )
            )
            return PolicyDecision(
                allowed=len(violations) == 0,
                event=event,
                policy_version=pver,
                violations=violations,
            )

        if event == EnforcementEvent.BEFORE_COMMIT:
            violations: list[Violation] = []
            if payload.get("approved") is False:
                violations.append(
                    Violation(
                        code=ViolationCode.APPROVAL_REQUIRED,
                        stage=ViolationStage.COMMIT,
                        rule_id="BEFORE_COMMIT_APPROVAL_REQUIRED",
                        repairable=False,
                        sanitized_detail="Human approval is required before commit.",
                    )
                )
            plan = _coerce_plan(payload.get("plan"))
            conn = payload.get("conn")
            if plan is not None:
                if isinstance(conn, sqlite3.Connection):
                    plan_dec = self.check_plan(plan, policy, principal, scope, conn)
                    violations.extend(plan_dec.violations)
                else:
                    whole_tracker = tracker or CumulativeBudgetTracker(policy.budgets)
                    violations.extend(whole_tracker.evaluate_whole_plan(plan))
                    for action in plan.topological_order():
                        if action.kind == ActionKind.WRITE:
                            violations.extend(
                                self._enforcer._check_contract_tables_and_fields(action, policy)
                            )
                            _ok, rule_v = evaluate_policy_rules(
                                policy,
                                tool=action.tool,
                                kind="write",
                                args=action.args,
                                target_branches=list(scope.branch_ids),
                                has_evidence=bool(action.evidence_ids),
                                action_id=action.action_id,
                                optional=action.optional,
                            )
                            violations.extend(rule_v)
            return PolicyDecision(
                allowed=len(violations) == 0,
                event=EnforcementEvent.BEFORE_COMMIT,
                policy_version=pver,
                violations=violations,
            )

        return PolicyDecision(
            allowed=False,
            event=event,
            policy_version=pver,
            violations=[
                Violation(
                    code=ViolationCode.UNAUTHORIZED_TOOL,
                    stage=ViolationStage.POLICY,
                    rule_id="UNSUPPORTED_ENFORCEMENT_EVENT",
                    repairable=False,
                    sanitized_detail=f"Unsupported enforcement event '{event}'.",
                )
            ],
        )


PolicyEngine = DefaultPolicyService
