"""Shared execution kernel (`execute_plan`) and `Simulator` service (BE3).

CRITICAL TRANSACTION OWNERSHIP RULE:
- `execute_plan(conn, ...)` NEVER opens, commits, or rolls back transactions.
  BE2 calls `execute_plan` inside `BEGIN IMMEDIATE` during atomic commit (Sprint 2).
- `Simulator.run(...)` owns creation and disposal of its isolated in-memory SQLite
  snapshot (`SandboxSnapshot`), ensuring the operational DB file is never mutated.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from dataguard.core.base import utc_now
from dataguard.core.interfaces import PolicyService
from dataguard.core.plan import ActionKind, Plan, WriteToolName
from dataguard.core.policy_model import EffectivePolicy, EnforcementEvent, Principal, TaskScope
from dataguard.core.simulation import ActionTraceStep, DiffType, ResourceEffect, SimulationResult
from dataguard.core.violation import (
    Violation,
    ViolationCode,
    ViolationSeverity,
    ViolationStage,
)
from dataguard.db.connection import get_db_identity
from dataguard.simulation.diff import (
    capture_domain_state,
    collect_read_dependencies,
    compute_row_changes,
)
from dataguard.simulation.resources import (
    collect_affected_resource_keys,
    compute_plan_footprints,
)
from dataguard.simulation.sandbox import SandboxSnapshot
from dataguard.simulation.scheduler import CyclicDependencyError, schedule_plan
from dataguard.tools.handlers import ExecutionContext
from dataguard.tools.registry import ToolRegistry, get_default_tool_registry
from dataguard.verification.invariants import check_at_end_invariants, compute_source_records_digest
from dataguard.verification.verifier import BusinessVerifier


def execute_plan(
    conn: sqlite3.Connection,
    plan: Plan,
    policy: EffectivePolicy,
    principal: Principal,
    scope: TaskScope,
    *,
    simulated_at: datetime,
    policy_service: PolicyService | None = None,
    registry: ToolRegistry | None = None,
    verifier: BusinessVerifier | None = None,
    diff_type: DiffType = DiffType.PREDICTED,
    snapshot_id: str | None = None,
) -> SimulationResult:
    """Execute a typed Plan DAG on `conn`, verify all invariants, and return SimulationResult.

    NEVER calls BEGIN, COMMIT, or ROLLBACK on `conn`.
    Returns an empty `diff` whenever `verified` is False (no approvable diff on failure).
    """
    active_registry = registry or get_default_tool_registry()
    active_verifier = verifier or BusinessVerifier()

    identity = get_db_identity(conn)
    data_version = int(identity.get("data_version", 0))
    resolved_snapshot_id = snapshot_id or (
        f"snap-{identity.get('db_id', 'unknown')}-v{data_version}"
        f"-{identity.get('schema_version', 'none')}"
    )

    # 1. Server scope containment guard
    try:
        scope.validate_within_principal(principal)
    except ValueError:
        return SimulationResult(
            verified=False,
            plan_id=plan.plan_id,
            revision=plan.revision,
            diff_type=diff_type,
            violations=[
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.SIMULATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="SIM_PRINCIPAL_SCOPE_GUARD",
                    repairable=False,
                    sanitized_detail="Task scope exceeds authenticated principal authority.",
                )
            ],
            trace=[],
            diff=[],
            read_dependencies=[],
            resource_footprints={},
            snapshot_id=resolved_snapshot_id,
            data_version=data_version,
            simulated_at=simulated_at,
        )

    ctx = ExecutionContext(
        plan_id=plan.plan_id,
        revision=plan.revision,
        principal=principal,
        scope=scope,
        simulated_at=simulated_at,
    )

    # 2. Compute resource footprints & initial read dependencies before any mutation
    footprints = compute_plan_footprints(plan, active_registry)
    affected_resource_keys = collect_affected_resource_keys(footprints)
    read_dependencies = collect_read_dependencies(conn, ctx.tenant_id, scope, footprints)

    # 3. Schedule DAG with mandatory dependency inference
    try:
        scheduled = schedule_plan(plan)
    except CyclicDependencyError as exc:
        return SimulationResult(
            verified=False,
            plan_id=plan.plan_id,
            revision=plan.revision,
            diff_type=diff_type,
            violations=[
                Violation(
                    code=ViolationCode.CYCLIC_DEPENDENCY,
                    stage=ViolationStage.SIMULATION,
                    severity=ViolationSeverity.HARD,
                    rule_id="DAG_ACYCLIC_SCHEDULER",
                    repairable=False,
                    sanitized_detail=str(exc),
                )
            ],
            trace=[],
            diff=[],
            read_dependencies=read_dependencies,
            resource_footprints=footprints,
            snapshot_id=resolved_snapshot_id,
            data_version=data_version,
            simulated_at=simulated_at,
        )

    # 4. Capture baseline snapshot state and pre-existing violations
    baseline_state = capture_domain_state(conn, ctx.tenant_id)
    baseline_source_digest = compute_source_records_digest(conn, ctx.tenant_id)
    baseline_always = active_verifier.capture_baseline_violations(
        conn, ctx, baseline_source_digest=baseline_source_digest
    )
    baseline_at_end = check_at_end_invariants(conn, ctx.tenant_id, scope, plan)

    all_blocking_violations: list[Violation] = []
    trace: list[ActionTraceStep] = []
    failed_actions: set[str] = set()
    action_attribution: dict[tuple[str, str], str] = {}
    after_action_event = (
        EnforcementEvent.AFTER_REAL_ACTION
        if diff_type == DiffType.COMMITTED
        else EnforcementEvent.AFTER_SIM_ACTION
    )

    # 5. Deterministic serial action execution
    for order_idx, action in enumerate(scheduled.ordered_actions):
        if action.kind == ActionKind.READ:
            trace.append(
                ActionTraceStep(
                    action_id=action.action_id,
                    tool=action.tool,
                    order_index=order_idx,
                    status="PASSED",
                    pre_checks_passed=True,
                    post_checks_passed=True,
                    always_invariants_passed=True,
                    row_changes_count=0,
                    violations=[],
                )
            )
            continue

        # Skip downstream actions whose upstream prerequisite failed
        upstream_failed = [
            dep
            for dep in scheduled.effective_dependencies[action.action_id]
            if dep in failed_actions
        ]
        if upstream_failed:
            dep_violation = Violation(
                code=ViolationCode.PRECONDITION_FAILED,
                stage=ViolationStage.SIMULATION,
                severity=ViolationSeverity.HARD,
                action_id=action.action_id,
                rule_id="UPSTREAM_DEPENDENCY_FAILED",
                resource_keys=list(footprints[action.action_id].record_keys),
                repairable=True,
                sanitized_detail=(
                    f"Action skipped because upstream prerequisite(s) {upstream_failed} failed."
                ),
            )
            failed_actions.add(action.action_id)
            all_blocking_violations.append(dep_violation)
            trace.append(
                ActionTraceStep(
                    action_id=action.action_id,
                    tool=action.tool,
                    order_index=order_idx,
                    status="SKIPPED",
                    pre_checks_passed=False,
                    post_checks_passed=False,
                    always_invariants_passed=True,
                    row_changes_count=0,
                    violations=[dep_violation],
                )
            )
            continue

        action_violations: list[Violation] = []

        # 5a. Policy runtime hook BEFORE_SIM_ACTION
        if policy_service is not None:
            hook_decision = policy_service.on_runtime_event(
                EnforcementEvent.BEFORE_SIM_ACTION,
                policy,
                principal,
                scope,
                {
                    "action": action.model_dump(mode="json"),
                    "action_id": action.action_id,
                    "footprint": footprints[action.action_id].model_dump(mode="json"),
                    "conn": conn,
                },
            )
            if not hook_decision.allowed:
                hook_viols = hook_decision.violations or [
                    Violation(
                        code=ViolationCode.UNAUTHORIZED_TOOL,
                        stage=ViolationStage.POLICY,
                        action_id=action.action_id,
                        rule_id="BEFORE_SIM_ACTION_HOOK",
                        repairable=False,
                        sanitized_detail="Policy hook denied action before execution.",
                    )
                ]
                action_violations.extend(hook_viols)
                failed_actions.add(action.action_id)
                all_blocking_violations.extend(hook_viols)
                trace.append(
                    ActionTraceStep(
                        action_id=action.action_id,
                        tool=action.tool,
                        order_index=order_idx,
                        status="FAILED",
                        pre_checks_passed=False,
                        post_checks_passed=False,
                        always_invariants_passed=True,
                        row_changes_count=0,
                        violations=hook_viols,
                    )
                )
                continue

        # 5b. Backend-owned ToolContract preconditions
        registered = active_registry.get_write_tool(action.tool)
        contract = registered.contract
        pre_violations = active_verifier.check_preconditions(conn, action, ctx, contract)
        if pre_violations:
            failed_actions.add(action.action_id)
            all_blocking_violations.extend(pre_violations)
            trace.append(
                ActionTraceStep(
                    action_id=action.action_id,
                    tool=action.tool,
                    order_index=order_idx,
                    status="FAILED",
                    pre_checks_passed=False,
                    post_checks_passed=False,
                    always_invariants_passed=True,
                    row_changes_count=0,
                    violations=pre_violations,
                )
            )
            continue

        # 5c. Execute typed handler and capture exact per-action row changes
        pre_action_state = capture_domain_state(conn, ctx.tenant_id)
        step_resource_effects: list[ResourceEffect] = []
        payment_before_used: tuple[str, int, int] | None = None
        if action.tool == WriteToolName.ALLOCATE_PAYMENT.value:
            pid = str(action.args["payment_id"])
            p_row = conn.execute(
                "SELECT amount_vnd, effective_status FROM payments "
                "WHERE payment_id = ? AND tenant_id = ?",
                (pid, ctx.tenant_id),
            ).fetchone()
            if p_row is not None:
                limit_vnd = (
                    int(p_row["amount_vnd"]) if str(p_row["effective_status"]) == "Confirmed" else 0
                )
                used_row = conn.execute(
                    "SELECT COALESCE(SUM(amount_vnd), 0) FROM payment_allocations "
                    "WHERE payment_id = ? AND tenant_id = ? AND status = 'Active'",
                    (pid, ctx.tenant_id),
                ).fetchone()
                payment_before_used = (pid, int(used_row[0]) if used_row else 0, limit_vnd)
        try:
            active_registry.execute_action(conn, action, ctx)
        except Exception as exc:
            handler_viol = Violation(
                code=ViolationCode.HANDLER_EXCEPTION,
                stage=ViolationStage.SIMULATION,
                severity=ViolationSeverity.HARD,
                action_id=action.action_id,
                rule_id="TYPED_HANDLER_EXECUTION",
                resource_keys=list(footprints[action.action_id].record_keys),
                repairable=False,
                sanitized_detail=f"Handler execution failed: {type(exc).__name__}.",
            )
            failed_actions.add(action.action_id)
            all_blocking_violations.append(handler_viol)
            trace.append(
                ActionTraceStep(
                    action_id=action.action_id,
                    tool=action.tool,
                    order_index=order_idx,
                    status="FAILED",
                    pre_checks_passed=True,
                    post_checks_passed=False,
                    always_invariants_passed=False,
                    row_changes_count=0,
                    violations=[handler_viol],
                )
            )
            continue

        post_action_state = capture_domain_state(conn, ctx.tenant_id)
        if payment_before_used is not None:
            pid, before_used, limit_vnd = payment_before_used
            delta_vnd = int(action.args["amount_vnd"])
            after_used = before_used + delta_vnd
            step_resource_effects.append(
                ResourceEffect(
                    resource=f"payment:{pid}",
                    before_vnd=before_used,
                    delta_vnd=delta_vnd,
                    after_vnd=after_used,
                    limit_vnd=limit_vnd,
                    remaining_vnd=limit_vnd - after_used,
                )
            )
        action_changes = compute_row_changes(
            pre_action_state,
            post_action_state,
            action_id=action.action_id,
            declared_tables=set(contract.allowed_tables),
        )
        for ch in action_changes:
            action_attribution[(ch.table, ch.pk)] = action.action_id

        # 5d. Undeclared side-effects, contract postconditions, and ALWAYS invariants
        effect_violations = active_verifier.check_undeclared_effects(
            action, contract, policy, action_changes
        )
        post_violations = active_verifier.check_postconditions(
            conn,
            action,
            ctx,
            contract,
            baseline_source_digest=baseline_source_digest,
        )
        _all_always, always_blocking = active_verifier.check_always_against_baseline(
            conn,
            ctx,
            baseline_violations=baseline_always,
            baseline_source_digest=baseline_source_digest,
            affected_resource_keys=set(footprints[action.action_id].record_keys),
            action_id=action.action_id,
        )

        # 5e. Policy runtime hook AFTER_SIM_ACTION / AFTER_REAL_ACTION
        after_hook_violations: list[Violation] = []
        if policy_service is not None:
            after_decision = policy_service.on_runtime_event(
                after_action_event,
                policy,
                principal,
                scope,
                {
                    "action": action.model_dump(mode="json"),
                    "action_id": action.action_id,
                    "row_changes": [c.model_dump(mode="json") for c in action_changes],
                },
            )
            if not after_decision.allowed:
                after_hook_violations = after_decision.violations or [
                    Violation(
                        code=ViolationCode.BUDGET_EXCEEDED,
                        stage=ViolationStage.POLICY,
                        action_id=action.action_id,
                        rule_id="AFTER_ACTION_POLICY_HOOK",
                        repairable=False,
                        sanitized_detail="Policy hook rejected action after execution.",
                    )
                ]

        # Deduplicate per-action violations by (code, rule_id, resource_keys);
        # put baseline-compared `always_blocking` before `post_violations` so
        # BaselineDelta.WORSENED is preserved over uncompared postcondition defaults.
        seen_step_keys: set[tuple[Any, ...]] = set()
        for v in [
            *effect_violations,
            *always_blocking,
            *post_violations,
            *after_hook_violations,
        ]:
            vkey = (v.code, v.rule_id, tuple(sorted(v.resource_keys)))
            if vkey not in seen_step_keys:
                seen_step_keys.add(vkey)
                action_violations.append(v)

        post_ok = len(effect_violations) == 0 and len(post_violations) == 0
        always_ok = len(always_blocking) == 0 and len(after_hook_violations) == 0
        step_passed = len(action_violations) == 0

        if not step_passed:
            failed_actions.add(action.action_id)
            all_blocking_violations.extend(action_violations)

        step_status = "FAILED"
        if step_passed:
            step_status = (
                "WAITING_HUMAN"
                if action.tool == WriteToolName.CREATE_REVIEW_CASE.value
                else "PASSED"
            )

        trace.append(
            ActionTraceStep(
                action_id=action.action_id,
                tool=action.tool,
                order_index=order_idx,
                status=step_status,
                pre_checks_passed=True,
                post_checks_passed=post_ok,
                always_invariants_passed=always_ok,
                row_changes_count=len(action_changes),
                violations=action_violations,
                resource_effects=step_resource_effects,
            )
        )

    # 6. AT_END invariants & required TaskGoals
    _all_at_end, at_end_blocking = active_verifier.check_at_end(
        conn,
        ctx,
        plan,
        baseline_at_end=baseline_at_end,
        affected_resource_keys=affected_resource_keys,
    )
    all_blocking_violations.extend(at_end_blocking)

    # 7. Compute net exact diff before AFTER_SIM_PLAN hook
    final_state = capture_domain_state(conn, ctx.tenant_id)
    net_diff = compute_row_changes(
        baseline_state,
        final_state,
        action_attribution=action_attribution,
    )

    if policy_service is not None:
        plan_decision = policy_service.on_runtime_event(
            EnforcementEvent.AFTER_SIM_PLAN,
            policy,
            principal,
            scope,
            {
                "plan": plan.model_dump(mode="json"),
                "plan_id": plan.plan_id,
                "revision": plan.revision,
                "diff_count": len(net_diff),
                "diff": [c.model_dump(mode="json") for c in net_diff],
            },
        )
        if not plan_decision.allowed:
            all_blocking_violations.extend(
                plan_decision.violations
                or [
                    Violation(
                        code=ViolationCode.BUDGET_EXCEEDED,
                        stage=ViolationStage.POLICY,
                        rule_id="AFTER_SIM_PLAN_HOOK",
                        repairable=False,
                        sanitized_detail="Policy hook rejected plan after simulation.",
                    )
                ]
            )

    verified = len(all_blocking_violations) == 0
    return SimulationResult(
        verified=verified,
        plan_id=plan.plan_id,
        revision=plan.revision,
        diff_type=diff_type,
        violations=all_blocking_violations,
        trace=trace,
        diff=net_diff if verified else [],
        read_dependencies=read_dependencies,
        resource_footprints=footprints,
        snapshot_id=resolved_snapshot_id,
        data_version=data_version,
        simulated_at=simulated_at,
    )


class Simulator:
    """BE3 Stateful Simulation Engine implementing `SimulationService` protocol."""

    def __init__(
        self,
        *,
        policy_service: PolicyService | None = None,
        registry: ToolRegistry | None = None,
        verifier: BusinessVerifier | None = None,
    ) -> None:
        self._policy_service = policy_service
        self._registry = registry or get_default_tool_registry()
        self._verifier = verifier or BusinessVerifier()

    def run(
        self,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        *,
        db_path: str,
        simulated_at: datetime | None = None,
        pinned_snapshot: SandboxSnapshot | None = None,
    ) -> SimulationResult:
        """Run a Plan DAG inside an isolated SQLite snapshot without touching the live DB."""
        ts = simulated_at or utc_now()
        if pinned_snapshot is not None:
            clone = pinned_snapshot.clone()
            try:
                return self.execute_plan(
                    clone,
                    plan,
                    policy,
                    principal,
                    scope,
                    simulated_at=ts,
                    snapshot_id=pinned_snapshot.snapshot_id,
                )
            finally:
                clone.close()

        with SandboxSnapshot(db_path) as snapshot:
            clone = snapshot.clone()
            return self.execute_plan(
                clone,
                plan,
                policy,
                principal,
                scope,
                simulated_at=ts,
                snapshot_id=snapshot.snapshot_id,
            )

    def execute_plan(
        self,
        conn: sqlite3.Connection,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        *,
        simulated_at: datetime,
        diff_type: DiffType = DiffType.PREDICTED,
        snapshot_id: str | None = None,
    ) -> SimulationResult:
        """Execute a Plan DAG on a caller-owned connection (NEVER commits or rolls back)."""
        return execute_plan(
            conn,
            plan,
            policy,
            principal,
            scope,
            simulated_at=simulated_at,
            policy_service=self._policy_service,
            registry=self._registry,
            verifier=self._verifier,
            diff_type=diff_type,
            snapshot_id=snapshot_id,
        )


__all__ = ["Simulator", "execute_plan"]
