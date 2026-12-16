"""Atomic commit controller with BEGIN IMMEDIATE locking, drift guards, and rollback (BE-06B)."""

from __future__ import annotations

import json
import random
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from dataguard.audit.trail import AuditTrailService
from dataguard.core.base import ServiceNotReadyError, VersionStamp, sha256_canonical, utc_now
from dataguard.core.execution import (
    ApprovalDecision,
    ApprovalPackage,
    CommitReceipt,
    RunOutcome,
    RunStatus,
    TraceEvent,
    is_valid_run_transition,
)
from dataguard.core.interfaces import PolicyService, SimulationService
from dataguard.core.plan import Plan
from dataguard.core.policy_model import EnforcementEvent, Principal, TaskScope
from dataguard.core.settings import AppSettings, load_settings
from dataguard.core.simulation import RowChange, SimulationResult
from dataguard.core.violation import Violation, ViolationCode, ViolationStage
from dataguard.db.connection import get_connection
from dataguard.execution.approval import (
    DEFAULT_APPROVAL_TTL_MINUTES,
    ApprovalManager,
    ExecutionConflictError,
    ExecutionForbiddenError,
    ExecutionNotFoundError,
    ExecutionValidationError,
    _as_utc,
    compute_diff_hash,
)
from dataguard.execution.revalidate import revalidate_before_commit
from dataguard.harness.store import make_trace_event
from dataguard.policy.budgets import CumulativeBudgetTracker

if TYPE_CHECKING:
    from dataguard.identity.session import SessionManager


class ExecutionDriftError(ExecutionConflictError):
    """Raised when commit aborts prior to domain writes because state drifted."""

    def __init__(
        self,
        message: str,
        *,
        violations: list[Violation] | None = None,
        reasons: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = RunStatus.DRIFTED
        self.violations: list[Violation] = list(violations or [])
        self.reasons: list[str] = list(reasons or [])


class ExecutionRollbackError(ExecutionConflictError):
    """Raised when real execution fails or mismatches diff and rolls back."""

    def __init__(
        self,
        message: str,
        *,
        violations: list[Violation] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = RunStatus.ROLLED_BACK
        self.violations: list[Violation] = list(violations or [])


def _acquire_immediate_connection(
    db_path: Path,
    *,
    max_wait_seconds: float = 10.0,
) -> sqlite3.Connection:
    """Open writable SQLite connection and acquire an exclusive BEGIN IMMEDIATE lock."""
    deadline = time.monotonic() + max_wait_seconds
    while True:
        conn: sqlite3.Connection | None = None
        try:
            conn = get_connection(db_path)
            if conn.in_transaction:
                conn.rollback()
            conn.execute("BEGIN IMMEDIATE")
            return conn
        except sqlite3.OperationalError as exc:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            msg = str(exc).lower()
            if ("locked" in msg or "busy" in msg) and time.monotonic() < deadline:
                time.sleep(0.015 + random.uniform(0.0, 0.035))
                continue
            raise


def _append_audit_event(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    tenant_id: str,
    branch_ids: list[str],
    stage: str,
    event_type: str,
    actor_id: str,
    payload: dict[str, Any],
    timestamp: datetime,
    audit_trail: Any | None = None,
) -> TraceEvent:
    """Append a strictly chained audit event inside the active database transaction."""
    if audit_trail is not None and hasattr(audit_trail, "append_event"):
        return audit_trail.append_event(
            conn,
            run_id=run_id,
            tenant_id=tenant_id,
            branch_ids=branch_ids,
            stage=stage,
            event_type=event_type,
            actor_id=actor_id,
            timestamp=_as_utc(timestamp),
            payload=payload,
        )

    last = conn.execute(
        "SELECT seq, event_hash FROM audit_events WHERE run_id = ? ORDER BY seq DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    next_seq = int(last["seq"]) + 1 if last is not None else 1
    prev_hash = str(last["event_hash"]) if last is not None else None

    event = make_trace_event(
        run_id=run_id,
        seq=next_seq,
        stage=stage,
        event_type=event_type,
        actor_id=actor_id,
        payload=payload,
        prev_hash=prev_hash,
        timestamp=_as_utc(timestamp),
    )

    conn.execute(
        """
        INSERT INTO audit_events (
            event_id, run_id, tenant_id, branch_ids_json, seq, stage,
            event_type, actor_id, timestamp, payload_json, prev_hash, event_hash
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event.event_id,
            event.run_id,
            tenant_id,
            json.dumps(sorted(branch_ids)),
            event.seq,
            event.stage,
            event.event_type,
            event.actor_id,
            event.timestamp.isoformat(),
            json.dumps(event.payload, sort_keys=True, default=str),
            event.prev_hash,
            event.event_hash,
        ),
    )

    return event


def _receipt_from_row(row: sqlite3.Row) -> CommitReceipt:
    diff_raw = json.loads(str(row["committed_diff_json"]))
    committed_diff = [RowChange.model_validate(item) for item in diff_raw]
    return CommitReceipt(
        receipt_id=str(row["receipt_id"]),
        run_id=str(row["run_id"]),
        package_hash=str(row["package_hash"]),
        idempotency_key=str(row["idempotency_key"]),
        committed_by=str(row["committed_by"]),
        committed_at=_as_utc(datetime.fromisoformat(str(row["committed_at"]))),
        data_version_before=int(row["data_version_before"]),
        data_version_after=int(row["data_version_after"]),
        committed_diff=committed_diff,
        status=RunStatus(str(row["status"])),
        audit_head_hash=str(row["audit_head_hash"]),
    )


def _group_changes_by_action(diff: list[RowChange]) -> list[tuple[str | None, list[RowChange]]]:
    groups: dict[str | None, list[RowChange]] = {}
    order: list[str | None] = []
    for change in diff:
        key = change.action_id
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(change)
    return [(k, groups[k]) for k in order]


class CommitController:
    """Execute approved plans atomically inside BEGIN IMMEDIATE with drift & diff guards."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        simulation_service: SimulationService | None = None,
        settings: AppSettings | None = None,
        policy_service: PolicyService | None = None,
        session_manager: SessionManager | None = None,
        clock: Callable[[], datetime] = utc_now,
        audit_trail: Any | None = None,
    ) -> None:
        self._db_path = Path(db_path)
        self._settings = settings or load_settings()
        self._simulation_service = simulation_service
        self._policy_service = policy_service
        self._session_manager = session_manager
        self._clock = clock
        self._audit_trail = audit_trail or AuditTrailService(
            self._db_path,
            settings=self._settings,
        )

    def _get_policy_service(self) -> PolicyService:
        if self._policy_service is None:
            from dataguard.policy import DefaultPolicyService

            self._policy_service = DefaultPolicyService(self._settings)
        return self._policy_service

    def _get_session_manager(self) -> SessionManager:
        if self._session_manager is None:
            from dataguard.identity.session import SessionManager

            self._session_manager = SessionManager(self._settings)
        return self._session_manager

    def commit(
        self,
        run_id: str,
        package_hash: str,
        actor: Principal,
        idempotency_key: str,
    ) -> CommitReceipt:
        """Atomically revalidate, execute, diff-verify, and commit an approved run."""
        clean_key = idempotency_key.strip() if idempotency_key else ""
        if not clean_key:
            raise ExecutionValidationError("Idempotency-Key is mandatory for commit.")
        if not package_hash or not package_hash.strip():
            raise ExecutionValidationError("package_hash is mandatory for commit.")

        request_hash = sha256_canonical({"run_id": run_id, "package_hash": package_hash})
        policy_service = self._get_policy_service()
        session_manager = self._get_session_manager()

        conn = _acquire_immediate_connection(self._db_path)
        try:
            # 1. Check run existence and caller scope (404 non-leakage on out-of-scope runs)
            run_row = conn.execute(
                "SELECT * FROM workflow_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run_row is None:
                conn.rollback()
                raise ExecutionNotFoundError("Run not found or outside authorized scope.")

            run_tenant = str(run_row["tenant_id"])
            run_branches = list(json.loads(str(run_row["branch_ids_json"])))
            if actor.tenant_id != run_tenant or not set(run_branches).issubset(
                set(actor.branch_ids)
            ):
                conn.rollback()
                raise ExecutionNotFoundError("Run not found or outside authorized scope.")

            # 2. Idempotency check (exact replay returns saved CommitReceipt)
            existing_idem = conn.execute(
                "SELECT * FROM commit_receipts WHERE tenant_id = ? AND idempotency_key = ?",
                (run_tenant, clean_key),
            ).fetchone()
            if existing_idem is not None:
                if str(existing_idem["request_hash"]) != request_hash:
                    conn.rollback()
                    raise ExecutionConflictError(
                        "Idempotency-Key already bound to a different commit payload."
                    )
                receipt = _receipt_from_row(existing_idem)
                conn.rollback()
                return receipt

            existing_pkg_receipt = conn.execute(
                "SELECT 1 FROM commit_receipts WHERE package_hash = ?",
                (package_hash,),
            ).fetchone()
            current_status_str = str(run_row["status"])
            if existing_pkg_receipt is not None or current_status_str in (
                RunStatus.COMMITTED.value,
                RunStatus.PARTIAL_COMPLETED.value,
            ):
                conn.rollback()
                raise ExecutionConflictError("Approval package has already been committed.")

            # 3. Validate approval package, decision, expiry, and run state
            pkg_row = conn.execute(
                "SELECT * FROM approval_packages WHERE run_id = ? AND package_hash = ?",
                (run_id, package_hash),
            ).fetchone()
            if pkg_row is None or str(run_row["package_hash"] or "") != package_hash:
                conn.rollback()
                raise ExecutionConflictError(
                    "Approval package hash does not match the active package for this run."
                )
            if int(pkg_row["invalidated"]) == 1:
                reason_text = str(pkg_row["invalidation_reason"] or "invalidated")
                conn.rollback()
                raise ExecutionConflictError(
                    f"Approval package has been invalidated ({reason_text})."
                )

            now = _as_utc(self._clock())
            expires_at = _as_utc(datetime.fromisoformat(str(pkg_row["expires_at"])))
            if now >= expires_at:
                conn.execute(
                    "UPDATE approval_packages SET invalidated = 1, "
                    "invalidation_reason = 'expired' WHERE package_hash = ?",
                    (package_hash,),
                )
                conn.commit()
                raise ExecutionConflictError("Approval package has expired.")

            if current_status_str != RunStatus.APPROVED.value:
                conn.rollback()
                raise ExecutionConflictError(
                    f"Run '{run_id}' is in status '{current_status_str}' and cannot be committed."
                )

            dec_row = conn.execute(
                "SELECT * FROM approval_decisions WHERE package_hash = ? AND run_id = ?",
                (package_hash, run_id),
            ).fetchone()
            if dec_row is None or int(dec_row["approved"]) != 1:
                conn.rollback()
                raise ExecutionConflictError("Approval package has not been approved.")

            # Deserialize persisted execution inputs
            if (
                run_row["plan_json"] is None
                or run_row["scope_json"] is None
                or run_row["simulation_json"] is None
            ):
                conn.rollback()
                raise ExecutionValidationError(
                    "Workflow run is missing persisted plan, scope, or simulation artifact."
                )

            plan = Plan.model_validate_json(str(run_row["plan_json"]))
            scope = TaskScope.model_validate_json(str(run_row["scope_json"]))
            simulation = SimulationResult.model_validate_json(str(run_row["simulation_json"]))
            outcome = RunOutcome.model_validate_json(str(run_row["outcome_json"]))
            package = ApprovalPackage(
                package_id=str(pkg_row["package_id"]),
                run_id=str(pkg_row["run_id"]),
                plan_id=str(pkg_row["plan_id"]),
                revision=int(pkg_row["revision"]),
                package_hash=str(pkg_row["package_hash"]),
                plan_hash=str(pkg_row["plan_hash"]),
                diff_hash=str(pkg_row["diff_hash"]),
                read_deps_hash=str(pkg_row["read_deps_hash"]),
                goal_refs=list(json.loads(str(pkg_row["goal_refs_json"]))),
                requester_id=str(pkg_row["requester_id"]),
                tenant_id=str(pkg_row["tenant_id"]),
                branch_ids=list(json.loads(str(pkg_row["branch_ids_json"]))),
                versions=VersionStamp.model_validate_json(str(pkg_row["versions_json"])),
                db_identity=str(pkg_row["db_identity"]),
                simulated_at=_as_utc(datetime.fromisoformat(str(pkg_row["simulated_at"]))),
                expires_at=expires_at,
                created_at=_as_utc(datetime.fromisoformat(str(pkg_row["created_at"]))),
            )
            decision = ApprovalDecision(
                decision_id=str(dec_row["decision_id"]),
                package_hash=str(dec_row["package_hash"]),
                approver_id=str(dec_row["approver_id"]),
                approved=bool(int(dec_row["approved"])),
                reason=str(dec_row["reason"]),
                approver_permission_version=int(dec_row["approver_permission_version"]),
                decided_at=_as_utc(datetime.fromisoformat(str(dec_row["decided_at"]))),
            )

            # 4. State Drift & Live Authority Revalidation inside BEGIN IMMEDIATE
            drift_check = revalidate_before_commit(
                conn,
                package=package,
                decision=decision,
                plan=plan,
                scope=scope,
                simulation=simulation,
                actor=actor,
                policy_service=policy_service,
                session_manager=session_manager,
                settings=self._settings,
            )

            if drift_check.authority_revoked:
                conn.rollback()
                raise ExecutionForbiddenError(
                    drift_check.authority_error
                    or "Current requester, approver, or actor authority is revoked or stale."
                )

            if drift_check.drifted:
                assert is_valid_run_transition(RunStatus.APPROVED, RunStatus.DRIFTED)
                drift_summary = "; ".join(drift_check.reasons)
                conn.execute(
                    "UPDATE approval_packages SET invalidated = 1, "
                    "invalidation_reason = ? WHERE package_hash = ?",
                    (f"state_drift: {drift_summary[:240]}", package_hash),
                )
                outcome.status = RunStatus.DRIFTED
                outcome.violations.extend(drift_check.violations)
                conn.execute(
                    "UPDATE workflow_runs SET status = ?, outcome_json = ?, updated_at = ? "
                    "WHERE run_id = ?",
                    (
                        RunStatus.DRIFTED.value,
                        outcome.model_dump_json(),
                        now.isoformat(),
                        run_id,
                    ),
                )
                actor_id = (
                    drift_check.current_actor.user_id
                    if drift_check.current_actor is not None
                    else actor.user_id
                )
                _append_audit_event(
                    conn,
                    run_id=run_id,
                    tenant_id=run_tenant,
                    branch_ids=run_branches,
                    stage="COMMIT",
                    event_type="COMMIT_ABORTED_DRIFT",
                    actor_id=actor_id,
                    payload={"package_hash": package_hash, "reasons": drift_check.reasons},
                    timestamp=now,
                    audit_trail=self._audit_trail,
                )
                conn.commit()
                raise ExecutionDriftError(
                    f"Commit aborted due to state drift: {drift_summary}",
                    violations=drift_check.violations,
                    reasons=drift_check.reasons,
                )

            current_policy = drift_check.current_policy
            current_requester = drift_check.current_requester
            current_actor = drift_check.current_actor
            assert current_policy is not None
            assert current_requester is not None
            assert current_actor is not None

            # 5. Policy BEFORE_COMMIT & static/live plan recheck
            pre_commit_dec = policy_service.on_runtime_event(
                EnforcementEvent.BEFORE_COMMIT,
                current_policy,
                current_requester,
                scope,
                {"plan": plan, "conn": conn, "approved": True},
            )
            plan_dec = policy_service.check_plan(
                plan,
                current_policy,
                current_requester,
                scope,
                conn,
            )
            if not pre_commit_dec.allowed or not plan_dec.allowed:
                policy_violations = (
                    list(pre_commit_dec.violations)
                    if pre_commit_dec.violations
                    else list(plan_dec.violations)
                )
                self._mark_rolled_back_and_commit(
                    conn,
                    run_id=run_id,
                    package_hash=package_hash,
                    tenant_id=run_tenant,
                    branch_ids=run_branches,
                    actor_id=current_actor.user_id,
                    outcome=outcome,
                    violations=policy_violations,
                    reason="policy_rejected_at_commit",
                    event_type="COMMIT_POLICY_DENIED",
                    timestamp=now,
                )
                raise ExecutionRollbackError(
                    "Commit blocked by runtime policy enforcement; run marked ROLLED_BACK.",
                    violations=policy_violations,
                )

            # 6. Execute domain mutations through BE3 SimulationService inside SAVEPOINT
            if self._simulation_service is None:
                conn.rollback()
                raise ExecutionValidationError(
                    "SimulationService must be configured on CommitController before commit."
                )

            conn.execute("SAVEPOINT sp_domain_commit")
            try:
                exec_result = self._simulation_service.execute_plan(
                    conn,
                    plan,
                    current_policy,
                    current_requester,
                    scope,
                    simulated_at=package.simulated_at,
                )
            except ServiceNotReadyError:
                conn.execute("ROLLBACK TO SAVEPOINT sp_domain_commit")
                conn.execute("RELEASE SAVEPOINT sp_domain_commit")
                raise
            except Exception as exc:
                conn.execute("ROLLBACK TO SAVEPOINT sp_domain_commit")
                conn.execute("RELEASE SAVEPOINT sp_domain_commit")
                handler_v = Violation(
                    code=ViolationCode.HANDLER_EXCEPTION,
                    stage=ViolationStage.COMMIT,
                    rule_id="commit-handler-exception",
                    resource_keys=[run_id],
                    repairable=False,
                    allowed_repair_ops=[],
                    sanitized_detail=(
                        f"Domain execution raised {type(exc).__name__}; rolled back: {exc}"
                    ),
                    evidence_ids=[],
                )
                self._mark_rolled_back_and_commit(
                    conn,
                    run_id=run_id,
                    package_hash=package_hash,
                    tenant_id=run_tenant,
                    branch_ids=run_branches,
                    actor_id=current_actor.user_id,
                    outcome=outcome,
                    violations=[handler_v],
                    reason=f"handler_exception: {type(exc).__name__}",
                    event_type="COMMIT_ROLLED_BACK",
                    timestamp=now,
                )
                raise ExecutionRollbackError(
                    f"Domain execution failed and rolled back cleanly: {exc}",
                    violations=[handler_v],
                ) from exc

            if not exec_result.verified or exec_result.violations:
                conn.execute("ROLLBACK TO SAVEPOINT sp_domain_commit")
                conn.execute("RELEASE SAVEPOINT sp_domain_commit")
                fail_violations = list(exec_result.violations) or [
                    Violation(
                        code=ViolationCode.HANDLER_EXCEPTION,
                        stage=ViolationStage.COMMIT,
                        rule_id="commit-unverified-execution",
                        resource_keys=[run_id],
                        repairable=False,
                        allowed_repair_ops=[],
                        sanitized_detail=(
                            "Real execution did not produce a verified result; rolled back."
                        ),
                        evidence_ids=[],
                    )
                ]
                self._mark_rolled_back_and_commit(
                    conn,
                    run_id=run_id,
                    package_hash=package_hash,
                    tenant_id=run_tenant,
                    branch_ids=run_branches,
                    actor_id=current_actor.user_id,
                    outcome=outcome,
                    violations=fail_violations,
                    reason="unverified_domain_execution",
                    event_type="COMMIT_ROLLED_BACK",
                    timestamp=now,
                )
                raise ExecutionRollbackError(
                    "Real execution returned unverified or violated state; rolled back cleanly.",
                    violations=fail_violations,
                )

            # Enforce AFTER_REAL_ACTION per action group and BEFORE_TX_COMMIT globally
            hook_violations: list[Violation] = []
            real_tracker = CumulativeBudgetTracker(current_policy.budgets)
            for action_id, group_changes in _group_changes_by_action(exec_result.diff):
                act_dec = policy_service.on_runtime_event(
                    EnforcementEvent.AFTER_REAL_ACTION,
                    current_policy,
                    current_requester,
                    scope,
                    {
                        "action_id": action_id,
                        "row_changes": group_changes,
                        "budget_tracker": real_tracker,
                    },
                )
                if not act_dec.allowed:
                    hook_violations.extend(act_dec.violations)

            tx_dec = policy_service.on_runtime_event(
                EnforcementEvent.BEFORE_TX_COMMIT,
                current_policy,
                current_requester,
                scope,
                {"plan": plan, "diff": exec_result.diff},
            )
            if not tx_dec.allowed:
                hook_violations.extend(tx_dec.violations)

            if hook_violations:
                conn.execute("ROLLBACK TO SAVEPOINT sp_domain_commit")
                conn.execute("RELEASE SAVEPOINT sp_domain_commit")
                self._mark_rolled_back_and_commit(
                    conn,
                    run_id=run_id,
                    package_hash=package_hash,
                    tenant_id=run_tenant,
                    branch_ids=run_branches,
                    actor_id=current_actor.user_id,
                    outcome=outcome,
                    violations=hook_violations,
                    reason="runtime_hook_violation",
                    event_type="COMMIT_ROLLED_BACK",
                    timestamp=now,
                )
                raise ExecutionRollbackError(
                    "Real execution violated post-action or pre-tx-commit policy; rolled back.",
                    violations=hook_violations,
                )

            # Exact 1:1 canonical diff comparison against approved ApprovalPackage.diff_hash
            actual_diff_hash = compute_diff_hash(exec_result)
            if actual_diff_hash != package.diff_hash:
                conn.execute("ROLLBACK TO SAVEPOINT sp_domain_commit")
                conn.execute("RELEASE SAVEPOINT sp_domain_commit")
                mismatch_v = Violation(
                    code=ViolationCode.DIFF_MISMATCH_ROLLBACK,
                    stage=ViolationStage.COMMIT,
                    rule_id="commit-diff-mismatch",
                    resource_keys=[run_id],
                    repairable=False,
                    allowed_repair_ops=[],
                    sanitized_detail=(
                        f"Actual diff hash '{actual_diff_hash}' did not match pre-approved "
                        f"diff hash '{package.diff_hash}'; rolled back."
                    ),
                    evidence_ids=[],
                )
                self._mark_rolled_back_and_commit(
                    conn,
                    run_id=run_id,
                    package_hash=package_hash,
                    tenant_id=run_tenant,
                    branch_ids=run_branches,
                    actor_id=current_actor.user_id,
                    outcome=outcome,
                    violations=[mismatch_v],
                    reason="diff_mismatch_rollback",
                    event_type="COMMIT_ROLLED_BACK",
                    timestamp=now,
                )
                raise ExecutionRollbackError(
                    "Actual execution diff mismatched approved package; rolled back cleanly.",
                    violations=[mismatch_v],
                )

            conn.execute("RELEASE SAVEPOINT sp_domain_commit")

            # 7. Bump system_state.data_version, record audit event & receipt, and COMMIT
            data_version_before = int(package.versions.data_version)
            data_version_after = data_version_before + 1
            conn.execute(
                "UPDATE system_state SET data_version = ?, updated_at = ? WHERE id = 1",
                (data_version_after, now.isoformat()),
            )

            target_status = (
                RunStatus.PARTIAL_COMPLETED
                if scope.allow_partial_completion and outcome.unresolved_goals
                else RunStatus.COMMITTED
            )
            assert is_valid_run_transition(RunStatus.APPROVED, target_status)

            commit_event = _append_audit_event(
                conn,
                run_id=run_id,
                tenant_id=run_tenant,
                branch_ids=run_branches,
                stage="COMMIT",
                event_type="COMMIT_SUCCEEDED",
                actor_id=current_actor.user_id,
                payload={
                    "package_hash": package_hash,
                    "idempotency_key": clean_key,
                    "data_version_before": data_version_before,
                    "data_version_after": data_version_after,
                    "diff_count": len(exec_result.diff),
                    "status": target_status.value,
                },
                timestamp=now,
                audit_trail=self._audit_trail,
            )

            receipt = CommitReceipt(
                receipt_id=f"RCP-{uuid4().hex[:12]}",
                run_id=run_id,
                package_hash=package_hash,
                idempotency_key=clean_key,
                committed_by=current_actor.user_id,
                committed_at=now,
                data_version_before=data_version_before,
                data_version_after=data_version_after,
                committed_diff=list(exec_result.diff),
                status=target_status,
                audit_head_hash=commit_event.event_hash,
            )

            conn.execute(
                """
                INSERT INTO commit_receipts (
                    receipt_id, run_id, package_hash, tenant_id, idempotency_key,
                    request_hash, committed_by, committed_at, data_version_before,
                    data_version_after, committed_diff_json, status, audit_head_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    receipt.receipt_id,
                    receipt.run_id,
                    receipt.package_hash,
                    run_tenant,
                    receipt.idempotency_key,
                    request_hash,
                    receipt.committed_by,
                    receipt.committed_at.isoformat(),
                    receipt.data_version_before,
                    receipt.data_version_after,
                    json.dumps(
                        [c.model_dump(mode="json") for c in receipt.committed_diff],
                        sort_keys=True,
                    ),
                    receipt.status.value,
                    receipt.audit_head_hash,
                ),
            )

            outcome.status = target_status
            outcome.receipt = receipt
            outcome.diff = list(exec_result.diff)
            conn.execute(
                "UPDATE workflow_runs SET status = ?, idempotency_key = ?, "
                "outcome_json = ?, updated_at = ? WHERE run_id = ?",
                (
                    target_status.value,
                    clean_key,
                    outcome.model_dump_json(),
                    now.isoformat(),
                    run_id,
                ),
            )

            conn.commit()
            return receipt
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()

    def _mark_rolled_back_and_commit(
        self,
        conn: sqlite3.Connection,
        *,
        run_id: str,
        package_hash: str,
        tenant_id: str,
        branch_ids: list[str],
        actor_id: str,
        outcome: RunOutcome,
        violations: list[Violation],
        reason: str,
        event_type: str,
        timestamp: datetime,
    ) -> None:
        assert is_valid_run_transition(RunStatus.APPROVED, RunStatus.ROLLED_BACK)
        conn.execute(
            "UPDATE approval_packages SET invalidated = 1, "
            "invalidation_reason = ? WHERE package_hash = ?",
            (reason, package_hash),
        )
        outcome.status = RunStatus.ROLLED_BACK
        outcome.violations.extend(violations)
        conn.execute(
            "UPDATE workflow_runs SET status = ?, outcome_json = ?, updated_at = ? "
            "WHERE run_id = ?",
            (
                RunStatus.ROLLED_BACK.value,
                outcome.model_dump_json(),
                timestamp.isoformat(),
                run_id,
            ),
        )
        _append_audit_event(
            conn,
            run_id=run_id,
            tenant_id=tenant_id,
            branch_ids=branch_ids,
            stage="COMMIT",
            event_type=event_type,
            actor_id=actor_id,
            payload={
                "package_hash": package_hash,
                "reason": reason,
                "violation_codes": [v.code.value for v in violations],
            },
            timestamp=timestamp,
            audit_trail=self._audit_trail,
        )
        conn.commit()


class DefaultExecutionService:
    """Unified BE2 ExecutionService combining approval packaging and atomic commit."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        simulation_service: SimulationService | None = None,
        settings: AppSettings | None = None,
        policy_service: PolicyService | None = None,
        session_manager: SessionManager | None = None,
        approval_ttl_minutes: int = DEFAULT_APPROVAL_TTL_MINUTES,
        clock: Callable[[], datetime] = utc_now,
        audit_trail: Any | None = None,
    ) -> None:
        self._settings = settings or load_settings()
        shared_audit = audit_trail or AuditTrailService(db_path, settings=self._settings)
        self._approval_manager = ApprovalManager(
            db_path=db_path,
            settings=self._settings,
            policy_service=policy_service,
            session_manager=session_manager,
            approval_ttl_minutes=approval_ttl_minutes,
            clock=clock,
            audit_trail=shared_audit,
        )
        self._commit_controller = CommitController(
            db_path,
            simulation_service=simulation_service,
            settings=self._settings,
            policy_service=policy_service,
            session_manager=session_manager,
            clock=clock,
            audit_trail=shared_audit,
        )

    @property
    def approval_manager(self) -> ApprovalManager:
        """Expose underlying ApprovalManager."""
        return self._approval_manager

    @property
    def commit_controller(self) -> CommitController:
        """Expose underlying CommitController."""
        return self._commit_controller

    def create_package(
        self,
        run_id: str,
        plan: Plan,
        simulation: SimulationResult,
        principal: Principal,
        scope: TaskScope,
    ) -> ApprovalPackage:
        """Persist a canonical pre-approval package."""
        return self._approval_manager.create_package(run_id, plan, simulation, principal, scope)

    def decide(
        self,
        run_id: str,
        package_hash: str,
        approver: Principal,
        approved: bool,
        reason: str,
    ) -> ApprovalDecision:
        """Record an immutable human approval or rejection decision."""
        return self._approval_manager.decide(run_id, package_hash, approver, approved, reason)

    def commit(
        self,
        run_id: str,
        package_hash: str,
        actor: Principal,
        idempotency_key: str,
    ) -> CommitReceipt:
        """Revalidate drift/authority and atomically commit domain mutations."""
        return self._commit_controller.commit(run_id, package_hash, actor, idempotency_key)


ExecutionEngine = DefaultExecutionService
