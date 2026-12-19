"""Verified Execution Harness prepare pipeline (S1: Planner/Plan -> Policy -> Simulation)."""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any

from dataguard.core.base import VersionStamp, sha256_canonical
from dataguard.core.execution import (
    DiscrepancyCaseSummary,
    RunOutcome,
    RunStageInfo,
    RunStatus,
    TraceEvent,
)
from dataguard.core.interfaces import ExecutionService, PolicyService, SimulationService
from dataguard.core.plan import Plan
from dataguard.core.policy_model import EffectivePolicy, Principal, TaskScope
from dataguard.core.settings import AppSettings
from dataguard.core.simulation import SimulationResult
from dataguard.core.violation import Violation, ViolationCode, ViolationStage
from dataguard.db.connection import get_connection
from dataguard.harness.sqlite_store import SqliteRunStore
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
from dataguard.repair.optimizer import solve
from dataguard.simulation.repair_session import PinnedRepairSession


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
        settings: AppSettings | None = None,
    ) -> None:
        self._policy_service = policy_service
        self._simulation_service = simulation_service
        self._db_path = Path(db_path)
        self._planner = planner
        self._run_store: RunStore = run_store or InMemoryRunStore()
        self._execution_service = execution_service
        self._settings = settings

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
        selection: dict | None = None,
        parent_run_id: str | None = None,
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
                "parent_run_id": parent_run_id,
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

        initial_outcome = RunOutcome(
            run_id=run_id,
            parent_run_id=parent_run_id,
            status=RunStatus.PREPARING,
            trace=list(trace),
        )
        reserved = self._run_store.create(
            RunRecord(
                run_id=run_id,
                tenant_id=principal.tenant_id,
                branch_ids=list(explicit_branch_ids or []),
                parent_run_id=parent_run_id,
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
                conn.execute("BEGIN")  # every page of a long read comes from one snapshot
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

            cases = []
            if isinstance(self._run_store, SqliteRunStore):
                bundle = planner_res.overview or planner_res.context_bundle
                payload = dict(
                    query=query,
                    branch_ids=explicit_branch_ids,
                    import_ids=import_ids or [],
                    date_start=explicit_date_start.isoformat() if explicit_date_start else None,
                    date_end_exclusive=explicit_date_end_exclusive.isoformat()
                    if explicit_date_end_exclusive
                    else None,
                    allow_partial_completion=bool(allow_partial_completion),
                )
                snapshot = {}
                if bundle and planner_res.scope:
                    planner_res.scope.validate_within_principal(principal)
                    cases = [DiscrepancyCaseSummary.model_validate(c) for c in bundle.cases]
                    snapshot = dict(
                        sources=selection["sources"] if selection else [],
                        orders={o["order_id"]: o["amount_vnd"] for o in bundle.orders},
                        payments={p["payment_id"]: p["amount_vnd"] for p in bundle.payments},
                        baseline_allocated=sum(
                            link["existing_allocated_vnd"] for link in bundle.eligible_links
                        ),
                        links=bundle.eligible_links,
                        evidence=bundle.available_evidence_ids,
                        scope=planner_res.scope.model_dump(mode="json"),
                    )
                self._run_store.save_inputs(run_id, payload, snapshot)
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
            if selection:
                for action in planner_res.plan.actions:
                    if any(
                        action.args.get(key) and action.args[key] not in selection[group]
                        for key, group in (
                            ("order_id", "orders"),
                            ("payment_id", "payments"),
                            ("source_record_id", "records"),
                        )
                    ) or not set(action.evidence_ids) <= set(selection["evidence"]):
                        stopped = RunOutcome(
                            run_id=run_id,
                            status=RunStatus.SAFE_STOP,
                            trace=trace,
                            violations=[
                                Violation(
                                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                                    stage=ViolationStage.POLICY,
                                    rule_id="IMPORT_SCOPE",
                                    repairable=False,
                                    sanitized_detail="Action outside confirmed sources.",
                                )
                            ],
                        )
                        self._run_store.transition(run_id, stopped.status, stopped)
                        return stopped
                planner_res.plan.trusted_context_ref = "CTX-" + sha256_canonical(selection)
            remaining = len(planner_res.remaining_order_ids)
            if remaining:
                _append_trace(
                    trace,
                    run_id=run_id,
                    stage="PLANNER",
                    event_type="BATCH_SELECTED",
                    actor_id=principal.user_id,
                    payload={
                        "order_count": len(planner_res.context_bundle.orders),
                        "remaining_order_count": remaining,
                    },
                )
            return self._verify_and_finalize(
                cases=cases,
                remaining=remaining,
                context=planner_res.context_bundle,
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
        cases: list[DiscrepancyCaseSummary] | None = None,
        remaining: int = 0,
        context=None,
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
                cases=cases or [],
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

        repairs = []
        unresolved = []
        original = plan
        can_repair = self._settings is not None and context is not None
        session = (
            PinnedRepairSession(self._db_path, scope, policy_service=self._policy_service)
            if can_repair
            else nullcontext()
        )
        with session as pinned:
            excluded = []
            initial_violations = None
            while True:
                with closing(
                    pinned.snapshot.clone() if pinned else _open_readonly_or_memory(self._db_path)
                ) as conn:
                    policy_decision = self._policy_service.check_plan(
                        plan, effective_policy, principal, scope, conn
                    )
                _append_trace(
                    trace,
                    run_id=run_id,
                    stage="POLICY",
                    event_type="POLICY_AUTHORIZED" if policy_decision.allowed else "POLICY_DENIED",
                    actor_id=principal.user_id,
                    payload={
                        "revision": plan.revision,
                        "allowed": policy_decision.allowed,
                        "policy_version": policy_decision.policy_version,
                        "violation_codes": [v.code.value for v in policy_decision.violations],
                    },
                )
                sim_result = None
                if policy_decision.allowed:
                    if pinned:
                        sim_result = pinned.simulate_revision(
                            plan, effective_policy, principal, simulated_at=simulated_at
                        )
                    else:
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
                        event_type="SIMULATION_VERIFIED"
                        if sim_result.verified
                        else "SIMULATION_FAILED",
                        actor_id=principal.user_id,
                        payload={
                            "revision": plan.revision,
                            "verified": sim_result.verified,
                            "snapshot_id": sim_result.snapshot_id,
                            "data_version": sim_result.data_version,
                            "diff_count": len(sim_result.diff),
                            "violation_codes": [v.code.value for v in sim_result.violations],
                        },
                    )
                if isinstance(self._run_store, SqliteRunStore):
                    self._run_store.save_revision(run_id, plan, policy_decision, sim_result)
                if sim_result and sim_result.verified:
                    break
                violations = sim_result.violations if sim_result else policy_decision.violations
                if repairs:
                    repairs[-1].remaining_violations = violations
                fatal = not violations or any(not v.repairable for v in violations)
                if pinned and not fatal and len(repairs) < self._settings.repair_max_iterations:
                    initial_violations = initial_violations or violations
                    graph = pinned.analyze(original, effective_policy)
                    result = solve(
                        original,
                        graph,
                        scope,
                        effective_policy,
                        initial_violations,
                        context,
                        self._settings,
                        excluded,
                    )
                    repairs.append(result)
                    _append_trace(
                        trace,
                        run_id=run_id,
                        stage="REPAIR",
                        event_type="EPCR_" + result.status.value,
                        actor_id=principal.user_id,
                        payload={
                            "attempt": len(repairs),
                            "operators": [e.op.value for e in result.edits],
                            "elapsed_ms": result.elapsed_ms,
                        },
                    )
                    if result.repaired_plan and not pinned.has_seen_plan(result.repaired_plan):
                        plan = result.repaired_plan
                        unresolved = sorted(
                            {
                                e.target_action_id
                                for e in result.edits
                                if e.op.value in ("SPLIT", "DEFER")
                            }
                        )
                        continue
                target_status = RunStatus.SAFE_STOP if fatal else RunStatus.NEEDS_REVIEW
                outcome = RunOutcome(
                    run_id=run_id,
                    status=target_status,
                    revision=plan.revision,
                    plan=plan,
                    cases=cases or [],
                    violations=violations,
                    trace=trace,
                    repairs=repairs,
                    unresolved_goals=[g.goal_id for g in scope.goals if g.required],
                )
                self._run_store.transition(
                    run_id, target_status, outcome, branch_ids=list(scope.branch_ids)
                )
                return outcome

        if not sim_result.diff:
            # No change is not the same as no work: open findings still need a person.
            # Repeated export rows are already one canonical payment, so they are only reported.
            open_cases = [
                c
                for c in cases or []
                if c.status == "Open" and c.discrepancy_type != "CONFIRMED_SOURCE_DUPLICATE"
            ]
            empty_status = RunStatus.NEEDS_REVIEW if open_cases else RunStatus.NOTHING_TO_DO
            if open_cases:
                _append_trace(
                    trace,
                    run_id=run_id,
                    stage="HARNESS",
                    event_type="NO_CHANGES_WITH_OPEN_CASES",
                    actor_id=principal.user_id,
                    payload={"open_case_count": len(open_cases)},
                )
            outcome = RunOutcome(
                run_id=run_id,
                status=empty_status,
                revision=plan.revision,
                plan=plan,
                cases=cases or [],
                violations=[],
                trace=trace,
                diff=[],
                package_hash=None,
                repairs=repairs,
                unresolved_goals=[g.goal_id for g in scope.goals if g.required]
                if open_cases
                else [],
            )
            self._run_store.transition(
                run_id,
                empty_status,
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
                    cases=cases or [],
                    repairs=repairs,
                    unresolved_goals=unresolved,
                    remaining_order_count=remaining,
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
            cases=cases or [],
            violations=[],
            trace=trace,
            diff=sim_result.diff,
            repairs=repairs,
            package_hash=package_hash,
            unresolved_goals=unresolved,
            remaining_order_count=remaining,
            stages=[
                RunStageInfo(
                    name="prepare",
                    label="Chuẩn bị",
                    status="DONE",
                    actor=principal.user_id,
                    at=trace[0].timestamp if trace else simulated_at,
                ),
                RunStageInfo(name="awaiting_approval", label="Chờ duyệt", status="ACTIVE"),
                RunStageInfo(name="approved", label="Đã duyệt", status="PENDING"),
                RunStageInfo(name="committed", label="Đã ghi sổ", status="PENDING"),
            ],
        )
        self._run_store.transition(
            run_id,
            RunStatus.AWAITING_APPROVAL,
            outcome,
            branch_ids=list(scope.branch_ids),
        )
        return outcome
