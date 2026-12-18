"""Verified Execution Harness prepare pipeline (S1: Planner/Plan -> Policy -> Simulation)."""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from dataguard.core.base import VersionStamp, sha256_canonical
from dataguard.core.execution import RunOutcome, RunStatus, TraceEvent
from dataguard.core.interfaces import ExecutionService, PolicyService, SimulationService
from dataguard.core.plan import Plan
from dataguard.core.policy_model import EffectivePolicy, Principal, TaskScope
from dataguard.core.simulation import SimulationResult
from dataguard.core.violation import Violation, ViolationCode, ViolationStage
from dataguard.db.connection import get_connection
from dataguard.harness.store import (
    InMemoryRunStore,
    RunRecord,
    RunStore,
    RunStoreError,
    make_trace_event,
)
from dataguard.planner.agent import PlannerAgent
from dataguard.planner.graph import PlannerResult, PlannerStatus
from dataguard.planner.intent import DEFAULT_BUSINESS_TZ


def compute_pre_approval_package_hash(
    *,
    plan: Plan,
    simulation: SimulationResult,
    policy: EffectivePolicy,
    principal: Principal,
    scope: TaskScope,
) -> str:
    """Compute canonical pre-approval package hash (excludes approval decision)."""
    payload = {
        "plan_id": plan.plan_id,
        "revision": plan.revision,
        "plan_hash": plan.canonical_hash(),
        "diff_hash": sha256_canonical([c.model_dump(mode="json") for c in simulation.diff]),
        "read_deps_hash": sha256_canonical(
            [d.model_dump(mode="json") for d in simulation.read_dependencies]
        ),
        "goal_refs": sorted(plan.goal_refs),
        "requester_id": principal.user_id,
        "tenant_id": scope.tenant_id,
        "branch_ids": sorted(scope.branch_ids),
        "data_version": simulation.data_version,
        "policy_hash": policy.policy_hash,
        "policy_version": policy.version,
        "simulated_at": simulation.simulated_at.isoformat(),
    }
    return sha256_canonical(payload)


def _append_trace(
    trace: list[TraceEvent],
    *,
    run_id: str,
    stage: str,
    event_type: str,
    actor_id: str,
    payload: dict[str, Any],
) -> None:
    prev_hash = trace[-1].event_hash if trace else None
    trace.append(
        make_trace_event(
            run_id=run_id,
            seq=len(trace) + 1,
            stage=stage,
            event_type=event_type,
            actor_id=actor_id,
            payload=payload,
            prev_hash=prev_hash,
        )
    )


def _open_readonly_or_memory(db_path: Path) -> sqlite3.Connection:
    if db_path.exists():
        return get_connection(db_path, read_only=True)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


class ExecutionHarness:
    """Sprint 1 Verified Execution Harness: Planner/Hand-written Plan -> Policy -> Simulation.

    Never executes direct operational DB mutations during `prepare` / `prepare_plan`.
    EPCR bounded repair loop is added in Sprint 3 (BE-12); atomic commit delegation in S2 (BE-08).
    """

    def __init__(
        self,
        *,
        policy_service: PolicyService,
        simulation_service: SimulationService,
        db_path: Path | str,
        planner: PlannerAgent | None = None,
        run_store: RunStore | None = None,
        execution_service: ExecutionService | None = None,
    ) -> None:
        self._policy_service = policy_service
        self._simulation_service = simulation_service
        self._db_path = Path(db_path)
        self._planner = planner
        self._run_store: RunStore = run_store or InMemoryRunStore()
        self._execution_service = execution_service

    @property
    def run_store(self) -> RunStore:
        return self._run_store

    def load_run(self, principal: Principal, run_id: str) -> RunOutcome:
        return self._run_store.get_scoped(principal, run_id).outcome

    def prepare(
        self,
        principal: Principal,
        *,
        query: str,
        import_ids: list[str] | None = None,
        explicit_branch_ids: list[str] | None = None,
        explicit_date_start: datetime | None = None,
        explicit_date_end_exclusive: datetime | None = None,
        allow_partial_completion: bool | None = None,
        reference_now: datetime | None = None,
        timezone_name: str = DEFAULT_BUSINESS_TZ,
        versions: VersionStamp | None = None,
        idempotency_key: str | None = None,
        simulated_at: datetime | None = None,
    ) -> RunOutcome:
        """Run full S1 prepare flow from Vietnamese natural-language query via LangGraph planner."""
        if self._planner is None:
            raise RuntimeError("ExecutionHarness.prepare requires a configured PlannerAgent.")

        input_hash = sha256_canonical(
            {
                "query": query.strip(),
                "import_ids": sorted(import_ids or []),
                "explicit_branch_ids": sorted(explicit_branch_ids or []),
                "explicit_date_start": (
                    explicit_date_start.isoformat() if explicit_date_start else None
                ),
                "explicit_date_end_exclusive": (
                    explicit_date_end_exclusive.isoformat() if explicit_date_end_exclusive else None
                ),
                "allow_partial_completion": allow_partial_completion,
            }
        )
        if idempotency_key:
            cached = self._run_store.lookup_idempotent(principal, idempotency_key, input_hash)
            if cached is not None:
                return cached.outcome

        run_id = f"RUN-{uuid.uuid4().hex[:10].upper()}"
        trace: list[TraceEvent] = []
        _append_trace(
            trace,
            run_id=run_id,
            stage="HARNESS",
            event_type="RUN_STARTED",
            actor_id=principal.user_id,
            payload={"source": "planner", "import_ids": list(import_ids or [])},
        )

        initial_outcome = RunOutcome(run_id=run_id, status=RunStatus.PREPARING, trace=list(trace))
        reserved = self._run_store.create(
            RunRecord(
                run_id=run_id,
                tenant_id=principal.tenant_id,
                branch_ids=list(explicit_branch_ids or []),
                requester_id=principal.user_id,
                status=RunStatus.PREPARING,
                outcome=initial_outcome,
                idempotency_key=idempotency_key,
                input_hash=input_hash,
            )
        )
        if reserved.run_id != run_id:
            return self.load_run(principal, reserved.run_id)

        with self._fail_reserved_run(principal, run_id):
            conn = _open_readonly_or_memory(self._db_path)
            try:
                planner_res: PlannerResult = self._planner.plan_task(
                    query=query,
                    principal=principal,
                    conn=conn,
                    reference_now=reference_now,
                    timezone_name=timezone_name,
                    explicit_branch_ids=explicit_branch_ids,
                    explicit_date_start=explicit_date_start,
                    explicit_date_end_exclusive=explicit_date_end_exclusive,
                    allow_partial_completion=allow_partial_completion,
                    versions=versions,
                )
            finally:
                conn.close()

            _append_trace(
                trace,
                run_id=run_id,
                stage="PLANNER",
                event_type=f"PLANNER_{planner_res.status.value}",
                actor_id=principal.user_id,
                payload={
                    "status": planner_res.status.value,
                    "read_call_count": len(planner_res.read_calls),
                    "validation_attempts": planner_res.validation_attempts,
                    "clarifications": [
                        c.model_dump(mode="json") for c in planner_res.clarifications
                    ],
                    "error_code": planner_res.error_code,
                },
            )

            if planner_res.status != PlannerStatus.PLAN_READY or planner_res.plan is None:
                status_map = {
                    PlannerStatus.CLARIFICATION_REQUIRED: RunStatus.NEEDS_REVIEW,
                    PlannerStatus.SCOPE_DENIED: RunStatus.SAFE_STOP,
                    PlannerStatus.READ_DENIED: RunStatus.SAFE_STOP,
                    PlannerStatus.VALIDATION_FAILED: RunStatus.FAILED,
                    PlannerStatus.PROVIDER_ERROR: RunStatus.FAILED,
                }
                target_status = status_map.get(planner_res.status, RunStatus.FAILED)
                outcome = RunOutcome(
                    run_id=run_id,
                    status=target_status,
                    revision=0,
                    plan=None,
                    violations=planner_res.violations,
                    trace=trace,
                    diff=[],
                    package_hash=None,
                )
                resolved_branches = (
                    list(planner_res.scope.branch_ids) if planner_res.scope is not None else None
                )
                self._run_store.transition(
                    run_id,
                    target_status,
                    outcome,
                    branch_ids=resolved_branches,
                )
                return outcome

            assert planner_res.scope is not None
            return self._verify_and_finalize(
                run_id=run_id,
                principal=principal,
                scope=planner_res.scope,
                plan=planner_res.plan,
                policy=None,
                trace=trace,
                simulated_at=simulated_at,
            )

    def prepare_plan(
        self,
        principal: Principal,
        scope: TaskScope,
        plan: Plan,
        *,
        policy: EffectivePolicy | None = None,
        idempotency_key: str | None = None,
        simulated_at: datetime | None = None,
    ) -> RunOutcome:
        """Run Policy -> Simulation verification on an explicit hand-written or fixture Plan DAG."""
        input_hash = sha256_canonical(
            {
                "scope": scope.model_dump(mode="json"),
                "plan_hash": plan.canonical_hash(),
                "plan_source": plan.source,
            }
        )
        if idempotency_key:
            cached = self._run_store.lookup_idempotent(principal, idempotency_key, input_hash)
            if cached is not None:
                return cached.outcome

        run_id = f"RUN-{uuid.uuid4().hex[:10].upper()}"
        trace: list[TraceEvent] = []
        _append_trace(
            trace,
            run_id=run_id,
            stage="HARNESS",
            event_type="RUN_STARTED",
            actor_id=principal.user_id,
            payload={"source": plan.source, "plan_id": plan.plan_id, "revision": plan.revision},
        )

        initial_outcome = RunOutcome(
            run_id=run_id,
            status=RunStatus.PREPARING,
            revision=plan.revision,
            plan=plan,
            trace=list(trace),
        )
        reserved = self._run_store.create(
            RunRecord(
                run_id=run_id,
                tenant_id=principal.tenant_id,
                branch_ids=list(scope.branch_ids),
                requester_id=principal.user_id,
                status=RunStatus.PREPARING,
                outcome=initial_outcome,
                idempotency_key=idempotency_key,
                input_hash=input_hash,
            )
        )
        if reserved.run_id != run_id:
            return self.load_run(principal, reserved.run_id)

        with self._fail_reserved_run(principal, run_id):
            return self._verify_and_finalize(
                run_id=run_id,
                principal=principal,
                scope=scope,
                plan=plan,
                policy=policy,
                trace=trace,
                simulated_at=simulated_at,
            )

    @contextmanager
    def _fail_reserved_run(self, principal: Principal, run_id: str) -> Iterator[None]:
        try:
            yield
        except Exception:
            # A request that raises after reservation must not leave a stale PREPARING run.
            # If packaging committed before the error, the persisted package remains authoritative.
            try:
                record = self._run_store.get_scoped(principal, run_id)
                if record.status == RunStatus.PREPARING:
                    trace = list(record.outcome.trace)
                    _append_trace(
                        trace,
                        run_id=run_id,
                        stage="HARNESS",
                        event_type="PREPARATION_FAILED",
                        actor_id=principal.user_id,
                        payload={},
                    )
                    failed = record.outcome.model_copy(
                        update={"status": RunStatus.FAILED, "trace": trace}
                    )
                    self._run_store.transition(run_id, RunStatus.FAILED, failed)
            except (RunStoreError, sqlite3.Error):
                # Preserve the original preparation error if storage is unavailable.
                pass
            raise

    def _verify_and_finalize(
        self,
        *,
        run_id: str,
        principal: Principal,
        scope: TaskScope,
        plan: Plan,
        policy: EffectivePolicy | None,
        trace: list[TraceEvent],
        simulated_at: datetime | None,
    ) -> RunOutcome:
        # 1. Re-validate server scope containment before policy/simulation
        try:
            scope.validate_within_principal(principal)
        except ValueError:
            violation = Violation(
                code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                stage=ViolationStage.POLICY,
                rule_id="HARNESS_PRINCIPAL_SCOPE_GUARD",
                repairable=False,
                sanitized_detail="Task scope exceeds authenticated principal authority.",
            )
            _append_trace(
                trace,
                run_id=run_id,
                stage="POLICY",
                event_type="SCOPE_REJECTED",
                actor_id=principal.user_id,
                payload={"violation_codes": [violation.code.value]},
            )
            outcome = RunOutcome(
                run_id=run_id,
                status=RunStatus.SAFE_STOP,
                revision=plan.revision,
                plan=plan,
                violations=[violation],
                trace=trace,
                diff=[],
                package_hash=None,
            )
            self._run_store.transition(
                run_id,
                RunStatus.SAFE_STOP,
                outcome,
                branch_ids=list(scope.branch_ids),
            )
            return outcome

        effective_policy = policy or self._policy_service.compile_effective_policy(principal, scope)

        # 2. Policy Enforcement check (BE2 boundary) on read-only DB connection
        conn = _open_readonly_or_memory(self._db_path)
        try:
            policy_decision = self._policy_service.check_plan(
                plan,
                effective_policy,
                principal,
                scope,
                conn,
            )
        finally:
            conn.close()

        _append_trace(
            trace,
            run_id=run_id,
            stage="POLICY",
            event_type="POLICY_AUTHORIZED" if policy_decision.allowed else "POLICY_DENIED",
            actor_id=principal.user_id,
            payload={
                "allowed": policy_decision.allowed,
                "policy_version": policy_decision.policy_version,
                "violation_codes": [v.code.value for v in policy_decision.violations],
            },
        )

        if not policy_decision.allowed:
            has_fatal = any(not v.repairable for v in policy_decision.violations) or not (
                policy_decision.violations
            )
            target_status = RunStatus.SAFE_STOP if has_fatal else RunStatus.NEEDS_REVIEW
            outcome = RunOutcome(
                run_id=run_id,
                status=target_status,
                revision=plan.revision,
                plan=plan,
                violations=policy_decision.violations,
                trace=trace,
                diff=[],
                package_hash=None,
            )
            self._run_store.transition(
                run_id,
                target_status,
                outcome,
                branch_ids=list(scope.branch_ids),
            )
            return outcome

        # 3. Stateful Simulation (BE3 boundary — isolated snapshot, no live DB mutation)
        sim_result = self._simulation_service.run(
            plan,
            effective_policy,
            principal,
            scope,
            db_path=str(self._db_path),
            simulated_at=simulated_at,
        )

        _append_trace(
            trace,
            run_id=run_id,
            stage="SIMULATION",
            event_type="SIMULATION_VERIFIED" if sim_result.verified else "SIMULATION_FAILED",
            actor_id=principal.user_id,
            payload={
                "verified": sim_result.verified,
                "snapshot_id": sim_result.snapshot_id,
                "data_version": sim_result.data_version,
                "diff_count": len(sim_result.diff),
                "violation_codes": [v.code.value for v in sim_result.violations],
            },
        )

        if not sim_result.verified:
            has_fatal = any(not v.repairable for v in sim_result.violations)
            target_status = RunStatus.SAFE_STOP if has_fatal else RunStatus.NEEDS_REVIEW
            outcome = RunOutcome(
                run_id=run_id,
                status=target_status,
                revision=plan.revision,
                plan=plan,
                violations=sim_result.violations,
                trace=trace,
                diff=[],
                package_hash=None,
                unresolved_goals=[g.goal_id for g in scope.goals if g.required],
            )
            self._run_store.transition(
                run_id,
                target_status,
                outcome,
                branch_ids=list(scope.branch_ids),
            )
            return outcome

        if not sim_result.diff:
            outcome = RunOutcome(
                run_id=run_id,
                status=RunStatus.NOTHING_TO_DO,
                revision=plan.revision,
                plan=plan,
                violations=[],
                trace=trace,
                diff=[],
                package_hash=None,
            )
            self._run_store.transition(
                run_id,
                RunStatus.NOTHING_TO_DO,
                outcome,
                branch_ids=list(scope.branch_ids),
            )
            return outcome

        if self._execution_service is not None:
            # Stage the trace before handing ownership of the state transition and hash
            # to the package writer. It persists both atomically with the approval package.
            self._run_store.transition(
                run_id,
                RunStatus.PREPARING,
                RunOutcome(
                    run_id=run_id,
                    status=RunStatus.PREPARING,
                    revision=plan.revision,
                    plan=plan,
                    trace=trace,
                ),
                branch_ids=list(scope.branch_ids),
            )
            self._execution_service.create_package(run_id, plan, sim_result, principal, scope)
            return self.load_run(principal, run_id)

        # Standalone harness consumers can still inspect a pre-approval outcome in memory.
        package_hash = compute_pre_approval_package_hash(
            plan=plan,
            simulation=sim_result,
            policy=effective_policy,
            principal=principal,
            scope=scope,
        )
        _append_trace(
            trace,
            run_id=run_id,
            stage="APPROVAL",
            event_type="PACKAGE_PREPARED",
            actor_id=principal.user_id,
            payload={"package_hash": package_hash, "diff_count": len(sim_result.diff)},
        )

        outcome = RunOutcome(
            run_id=run_id,
            status=RunStatus.AWAITING_APPROVAL,
            revision=plan.revision,
            plan=plan,
            violations=[],
            trace=trace,
            diff=sim_result.diff,
            package_hash=package_hash,
        )
        self._run_store.transition(
            run_id,
            RunStatus.AWAITING_APPROVAL,
            outcome,
            branch_ids=list(scope.branch_ids),
        )
        return outcome
