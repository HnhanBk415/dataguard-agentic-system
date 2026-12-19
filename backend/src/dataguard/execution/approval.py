"""Persistent pre-approval packages and separate human approval decision controller."""

from __future__ import annotations

import json
import random
import sqlite3
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dataguard.audit.trail import AuditTrailService
from dataguard.core.base import VersionStamp, sha256_canonical, utc_now
from dataguard.core.execution import (
    ApprovalDecision,
    ApprovalPackage,
    RunOutcome,
    RunStatus,
    is_valid_run_transition,
)
from dataguard.core.interfaces import PolicyService
from dataguard.core.plan import Plan
from dataguard.core.policy_model import EffectivePolicy, Principal, Role, TaskScope
from dataguard.core.settings import AppSettings, load_settings
from dataguard.core.simulation import SimulationResult
from dataguard.core.violation import Violation
from dataguard.db.connection import get_connection, get_db_identity
from dataguard.policy import DefaultPolicyService, load_business_rules_registry

if TYPE_CHECKING:
    from dataguard.identity.session import SessionManager

DEFAULT_APPROVAL_TTL_MINUTES = 720


def acquire_immediate_connection(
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


class ExecutionError(RuntimeError):
    """Base execution lifecycle error mapped deterministically to HTTP status codes."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "EXECUTION_ERROR",
        violations: list[Violation] | None = None,
    ) -> None:
        self.code = code
        self.violations = list(violations or [])
        super().__init__(message)


class ExecutionNotFoundError(ExecutionError):
    """Raised when a run is missing or outside caller tenant/branch scope (404 non-leakage)."""

    def __init__(self, message: str = "Run not found or outside authorized scope.") -> None:
        super().__init__(message, code="NOT_FOUND")


class ExecutionForbiddenError(ExecutionError):
    """Raised on missing approver role, self-approval, or revoked/insufficient authority (403)."""

    def __init__(
        self,
        message: str = "Principal is forbidden from performing this action.",
    ) -> None:
        super().__init__(message, code="FORBIDDEN")


class ExecutionConflictError(ExecutionError):
    """Raised on hash mismatch, expiry, stale state, duplicate decision, or idempotency clash."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "CONFLICT",
        violations: list[Violation] | None = None,
    ) -> None:
        super().__init__(message, code=code, violations=violations)


class ExecutionValidationError(ExecutionError):
    """Raised on invalid approval package inputs or missing rejection reason (422)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="VALIDATION_ERROR")


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _normalize_ts(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def compute_diff_hash(simulation: SimulationResult) -> str:
    """Compute canonical SHA-256 hash over SimulationResult diff rows."""
    return sha256_canonical([change.model_dump(mode="json") for change in simulation.diff])


def compute_read_deps_hash(simulation: SimulationResult) -> str:
    """Compute canonical SHA-256 hash over SimulationResult read dependencies."""
    return sha256_canonical([dep.model_dump(mode="json") for dep in simulation.read_dependencies])


def compute_approval_package_hash(
    *,
    run_id: str,
    plan: Plan,
    simulation: SimulationResult,
    requester_id: str,
    scope: TaskScope,
    versions: VersionStamp,
    db_identity: str,
) -> str:
    """Compute canonical pre-approval package hash (excludes ApprovalDecision by design)."""
    payload = {
        "run_id": run_id,
        "plan_id": plan.plan_id,
        "revision": plan.revision,
        "plan_hash": plan.canonical_hash(),
        "diff_hash": compute_diff_hash(simulation),
        "read_deps_hash": compute_read_deps_hash(simulation),
        "goal_refs": sorted(plan.goal_refs),
        "requester_id": requester_id,
        "tenant_id": scope.tenant_id,
        "branch_ids": sorted(scope.branch_ids),
        "versions": versions.model_dump(mode="json"),
        "db_identity": db_identity,
        "simulated_at": _normalize_ts(simulation.simulated_at).isoformat(),
    }
    return sha256_canonical(payload)


def _resolve_evidence_version(conn: sqlite3.Connection, plan: Plan) -> int:
    evidence_ids = sorted(
        {ev_id for action in plan.actions for ev_id in action.evidence_ids if ev_id}
    )
    if not evidence_ids:
        return 1
    table_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'evidence'"
    ).fetchone()
    if table_exists is None:
        return 1
    placeholders = ",".join("?" for _ in evidence_ids)
    row = conn.execute(
        f"SELECT MAX(evidence_version) AS max_ver FROM evidence "
        f"WHERE evidence_id IN ({placeholders})",
        evidence_ids,
    ).fetchone()
    if row is None or row["max_ver"] is None:
        return 1
    return int(row["max_ver"])


def _build_version_stamp(
    conn: sqlite3.Connection,
    *,
    plan: Plan,
    simulation: SimulationResult,
    policy: EffectivePolicy,
    rule_version_str: str,
    db_identity_info: dict[str, Any],
) -> VersionStamp:
    if plan.versions is not None:
        if plan.versions.data_version != int(db_identity_info["data_version"]):
            raise ExecutionConflictError(
                "Plan VersionStamp data_version does not match current database version."
            )
        return plan.versions

    max_ev_ver = _resolve_evidence_version(conn, plan)
    return VersionStamp(
        data_version=simulation.data_version,
        policy_version=f"v{policy.version}:{policy.policy_hash[:12]}",
        rule_version=rule_version_str,
        evidence_version=max_ev_ver,
        contract_version="contracts-v1",
        schema_version=str(db_identity_info.get("schema_version", "domain-0001")),
    )


class ApprovalManager:
    """Manages persistent pre-approval packages and immutable human approval decisions."""

    def __init__(
        self,
        *,
        db_path: Path | str,
        settings: AppSettings | None = None,
        policy_service: PolicyService | None = None,
        session_manager: SessionManager | None = None,
        approval_ttl_minutes: int = DEFAULT_APPROVAL_TTL_MINUTES,
        clock: Callable[[], datetime] = utc_now,
        audit_trail: Any | None = None,
    ) -> None:
        self._db_path = Path(db_path)
        self._settings = settings or load_settings(db_path=self._db_path)
        self._policy_service: PolicyService = policy_service or DefaultPolicyService(self._settings)
        if session_manager is None:
            from dataguard.identity.session import SessionManager

            session_manager = SessionManager(self._settings)
        self._session_manager = session_manager
        self._approval_ttl_minutes = max(1, approval_ttl_minutes)
        self._clock = clock
        self._audit_trail = audit_trail or AuditTrailService(
            self._db_path,
            settings=self._settings,
        )

    @property
    def db_path(self) -> Path:
        return self._db_path

    def create_package(
        self,
        run_id: str,
        plan: Plan,
        simulation: SimulationResult,
        principal: Principal,
        scope: TaskScope,
        *,
        now: datetime | None = None,
    ) -> ApprovalPackage:
        """Create and persist a canonical pre-approval ApprovalPackage (no decision yet)."""
        if not run_id or not run_id.strip():
            raise ExecutionValidationError("run_id must be non-empty.")

        try:
            scope.validate_within_principal(principal)
        except ValueError as exc:
            raise ExecutionForbiddenError(str(exc)) from exc

        if not simulation.verified:
            raise ExecutionValidationError(
                "Cannot create ApprovalPackage for an unverified simulation."
            )
        if not simulation.diff:
            raise ExecutionValidationError(
                "Cannot create ApprovalPackage for empty simulation diff (NOTHING_TO_DO)."
            )
        if simulation.plan_id != plan.plan_id or simulation.revision != plan.revision:
            raise ExecutionValidationError(
                "SimulationResult plan_id/revision does not match supplied Plan."
            )

        if not self._db_path.exists():
            raise ExecutionConflictError("Database does not exist; run migrations and seed first.")

        effective_policy = self._policy_service.compile_effective_policy(principal, scope)
        rules_reg = load_business_rules_registry(self._settings)
        created_at = _as_utc(now or self._clock())
        expires_at = created_at + timedelta(minutes=self._approval_ttl_minutes)
        simulated_at = _normalize_ts(simulation.simulated_at)

        conn = acquire_immediate_connection(self._db_path)
        try:
            try:
                identity_info = get_db_identity(conn)
                db_id = str(identity_info.get("db_id", "uninitialized"))
                if db_id == "uninitialized":
                    raise ExecutionConflictError("Database system_state is uninitialized.")

                current_data_ver = int(identity_info["data_version"])
                if simulation.data_version != current_data_ver:
                    raise ExecutionConflictError(
                        f"Database data_version drifted ({current_data_ver} != "
                        f"{simulation.data_version}); stale simulation cannot be packaged."
                    )

                versions = _build_version_stamp(
                    conn,
                    plan=plan,
                    simulation=simulation,
                    policy=effective_policy,
                    rule_version_str=rules_reg.rule_version_str,
                    db_identity_info=identity_info,
                )
                plan_hash = plan.canonical_hash()
                diff_hash = compute_diff_hash(simulation)
                read_deps_hash = compute_read_deps_hash(simulation)
                package_hash = compute_approval_package_hash(
                    run_id=run_id,
                    plan=plan,
                    simulation=simulation,
                    requester_id=principal.user_id,
                    scope=scope,
                    versions=versions,
                    db_identity=db_id,
                )
                package_id = f"PKG-{uuid.uuid4().hex[:12].upper()}"

                # Check if this exact package_hash already exists in approval_packages
                existing_pkg = conn.execute(
                    """
                    SELECT package_id, run_id, invalidated, invalidation_reason,
                           expires_at, created_at
                    FROM approval_packages
                    WHERE package_hash = ?
                    """,
                    (package_hash,),
                ).fetchone()
                if existing_pkg is not None:
                    if existing_pkg["run_id"] != run_id:
                        raise ExecutionConflictError(
                            "Approval package hash is already bound to another run."
                        )
                    if bool(existing_pkg["invalidated"]):
                        raise ExecutionConflictError(
                            "Approval package was already invalidated; prepare a new revision."
                        )
                    existing_exp = _as_utc(
                        datetime.fromisoformat(str(existing_pkg["expires_at"]))
                    )
                    if created_at >= existing_exp:
                        raise ExecutionConflictError(
                            "Existing identical approval package has expired; create a new "
                            "revision."
                        )
                    conn.rollback()
                    return ApprovalPackage(
                        package_id=str(existing_pkg["package_id"]),
                        run_id=run_id,
                        plan_id=plan.plan_id,
                        revision=plan.revision,
                        package_hash=package_hash,
                        plan_hash=plan_hash,
                        diff_hash=diff_hash,
                        read_deps_hash=read_deps_hash,
                        goal_refs=sorted(plan.goal_refs),
                        requester_id=principal.user_id,
                        tenant_id=scope.tenant_id,
                        branch_ids=sorted(scope.branch_ids),
                        versions=versions,
                        db_identity=db_id,
                        simulated_at=simulated_at,
                        expires_at=existing_exp,
                        created_at=_as_utc(
                            datetime.fromisoformat(str(existing_pkg["created_at"]))
                        ),
                    )

                # Ensure workflow run row exists or can validly move to AWAITING_APPROVAL
                existing_run = conn.execute(
                    "SELECT status, tenant_id, requester_id, outcome_json "
                    "FROM workflow_runs WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
                outcome = RunOutcome(
                    run_id=run_id,
                    status=RunStatus.AWAITING_APPROVAL,
                    revision=plan.revision,
                    plan=plan,
                    diff=simulation.diff,
                    package_hash=package_hash,
                )
                prev_trace = []

                if existing_run is not None:
                    if (
                        existing_run["tenant_id"] != scope.tenant_id
                        or existing_run["requester_id"] != principal.user_id
                    ):
                        raise ExecutionForbiddenError(
                            "Existing run ownership does not match requester principal."
                        )
                    cur_status = RunStatus(existing_run["status"])
                    if cur_status != RunStatus.AWAITING_APPROVAL and not is_valid_run_transition(
                        cur_status, RunStatus.AWAITING_APPROVAL
                    ):
                        raise ExecutionConflictError(
                            f"Run '{run_id}' in status '{cur_status.value}' cannot prepare "
                            f"a new approval package."
                        )
                    if existing_run["outcome_json"]:
                        prev_outcome = RunOutcome.model_validate_json(
                            str(existing_run["outcome_json"])
                        )
                        prev_trace = list(prev_outcome.trace)
                        outcome.parent_run_id = prev_outcome.parent_run_id
                        outcome.cases = list(prev_outcome.cases)
                        outcome.trace = list(prev_outcome.trace)
                        outcome.repairs = list(prev_outcome.repairs)
                        outcome.unresolved_goals = list(prev_outcome.unresolved_goals)
                        outcome.remaining_order_count = prev_outcome.remaining_order_count
                    conn.execute(
                        """
                        UPDATE workflow_runs
                        SET status = ?, revision = ?, branch_ids_json = ?,
                            plan_json = ?, scope_json = ?, policy_json = ?,
                            simulation_json = ?, outcome_json = ?, package_hash = ?,
                            updated_at = ?
                        WHERE run_id = ?
                        """,
                        (
                            RunStatus.AWAITING_APPROVAL.value,
                            plan.revision,
                            json.dumps(sorted(scope.branch_ids)),
                            plan.canonical_json(),
                            scope.canonical_json(),
                            effective_policy.canonical_json(),
                            simulation.canonical_json(),
                            outcome.canonical_json(),
                            package_hash,
                            created_at.isoformat(),
                            run_id,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO workflow_runs (
                            run_id, parent_run_id, tenant_id, branch_ids_json, requester_id,
                            status, revision, plan_json, scope_json, policy_json,
                            simulation_json, outcome_json, package_hash, created_at, updated_at
                        ) VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            run_id,
                            scope.tenant_id,
                            json.dumps(sorted(scope.branch_ids)),
                            principal.user_id,
                            RunStatus.AWAITING_APPROVAL.value,
                            plan.revision,
                            plan.canonical_json(),
                            scope.canonical_json(),
                            effective_policy.canonical_json(),
                            simulation.canonical_json(),
                            outcome.canonical_json(),
                            package_hash,
                            created_at.isoformat(),
                            created_at.isoformat(),
                        ),
                    )

                # Supersede any prior active package for the same run
                conn.execute(
                    """
                    UPDATE approval_packages
                    SET invalidated = 1, invalidation_reason = 'superseded_by_new_revision'
                    WHERE run_id = ? AND invalidated = 0
                    """,
                    (run_id,),
                )

                conn.execute(
                    """
                    INSERT INTO approval_packages (
                        package_id, package_hash, run_id, plan_id, revision,
                        plan_hash, diff_hash, read_deps_hash, goal_refs_json,
                        requester_id, tenant_id, branch_ids_json, versions_json,
                        db_identity, simulated_at, expires_at, invalidated,
                        invalidation_reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)
                    """,
                    (
                        package_id,
                        package_hash,
                        run_id,
                        plan.plan_id,
                        plan.revision,
                        plan_hash,
                        diff_hash,
                        read_deps_hash,
                        json.dumps(sorted(plan.goal_refs)),
                        principal.user_id,
                        scope.tenant_id,
                        json.dumps(sorted(scope.branch_ids)),
                        versions.canonical_json(),
                        db_id,
                        simulated_at.isoformat(),
                        expires_at.isoformat(),
                        created_at.isoformat(),
                    ),
                )

                if self._audit_trail is not None:
                    if prev_trace and hasattr(self._audit_trail, "ingest_prepare_trace"):
                        self._audit_trail.ingest_prepare_trace(
                            conn,
                            run_id=run_id,
                            tenant_id=scope.tenant_id,
                            branch_ids=sorted(scope.branch_ids),
                            events=prev_trace,
                        )
                    self._audit_trail.append_event(
                        conn,
                        run_id=run_id,
                        tenant_id=scope.tenant_id,
                        branch_ids=sorted(scope.branch_ids),
                        stage="APPROVAL",
                        event_type="PACKAGE_CREATED",
                        actor_id=principal.user_id,
                        timestamp=created_at,
                        payload={
                            "package_id": package_id,
                            "package_hash": package_hash,
                            "plan_id": plan.plan_id,
                            "revision": plan.revision,
                            "data_version": versions.data_version,
                            "expires_at": expires_at.isoformat(),
                        },
                    )

                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        finally:
            conn.close()

        return ApprovalPackage(
            package_id=package_id,
            run_id=run_id,
            plan_id=plan.plan_id,
            revision=plan.revision,
            package_hash=package_hash,
            plan_hash=plan_hash,
            diff_hash=diff_hash,
            read_deps_hash=read_deps_hash,
            goal_refs=sorted(plan.goal_refs),
            requester_id=principal.user_id,
            tenant_id=scope.tenant_id,
            branch_ids=sorted(scope.branch_ids),
            versions=versions,
            db_identity=db_id,
            simulated_at=simulated_at,
            expires_at=expires_at,
            created_at=created_at,
        )

    def _resolve_current_approver(self, approver: Principal) -> Principal:
        from dataguard.identity.session import AuthenticationError

        try:
            current = self._session_manager.resolve_current_principal(approver.user_id)
        except AuthenticationError as exc:
            raise ExecutionForbiddenError(str(exc)) from exc

        if current.tenant_id != approver.tenant_id:
            raise ExecutionForbiddenError("Approver tenant does not match server authority.")
        if current.permission_version != approver.permission_version:
            raise ExecutionForbiddenError(
                "Approver permission_version is stale; re-authentication required."
            )
        return current

    def decide(
        self,
        run_id: str,
        package_hash: str,
        approver: Principal,
        approved: bool,
        reason: str = "",
        *,
        now: datetime | None = None,
    ) -> ApprovalDecision:
        """Record an immutable single human ApprovalDecision bound to exact package_hash."""
        current_approver = self._resolve_current_approver(approver)
        decided_at = _as_utc(now or self._clock())

        if not self._db_path.exists():
            raise ExecutionNotFoundError("Run not found or outside authorized scope.")

        conn = acquire_immediate_connection(self._db_path)
        try:
            try:
                # 1. Lookup run and enforce strict 404 non-leakage on tenant/branch scope
                run_row = conn.execute(
                    """
                    SELECT run_id, tenant_id, branch_ids_json, requester_id, status,
                           outcome_json, package_hash
                    FROM workflow_runs
                    WHERE run_id = ?
                    """,
                    (run_id,),
                ).fetchone()

                if run_row is None or run_row["tenant_id"] != current_approver.tenant_id:
                    raise ExecutionNotFoundError("Run not found or outside authorized scope.")

                run_branches = [str(b) for b in json.loads(run_row["branch_ids_json"])]
                if not run_branches or not set(run_branches).issubset(
                    set(current_approver.branch_ids)
                ):
                    raise ExecutionNotFoundError("Run not found or outside authorized scope.")

                # 2. Enforce approver role and strict separation from requester (no self-approval)
                if Role.APPROVER not in current_approver.roles:
                    raise ExecutionForbiddenError(
                        "Principal lacks required 'approver' role to decide approval packages."
                    )

                if current_approver.user_id == run_row["requester_id"]:
                    raise ExecutionForbiddenError(
                        "Self-approval is strictly prohibited; approver must differ from requester."
                    )

                # 3. Rejection requires explicit non-empty reason
                cleaned_reason = reason.strip()
                if not approved and not cleaned_reason:
                    raise ExecutionValidationError("Rejection requires a non-empty reason.")

                # 4. Verify active package matching exact package_hash
                pkg_row = conn.execute(
                    """
                    SELECT package_id, package_hash, run_id, invalidated, invalidation_reason,
                           expires_at
                    FROM approval_packages
                    WHERE run_id = ? AND package_hash = ?
                    """,
                    (run_id, package_hash),
                ).fetchone()

                if (
                    pkg_row is None
                    or run_row["package_hash"] != package_hash
                    or bool(pkg_row["invalidated"])
                ):
                    raise ExecutionConflictError(
                        "Approval package hash does not match active package or has been "
                        "invalidated."
                    )

                # 5. Reject duplicate / CAS overwrite decisions
                existing_dec = conn.execute(
                    "SELECT decision_id FROM approval_decisions WHERE package_hash = ?",
                    (package_hash,),
                ).fetchone()
                if existing_dec is not None:
                    raise ExecutionConflictError(
                        "Decision has already been recorded for this approval package."
                    )

                # 6. Verify package has not expired (persist invalidation cleanly on expiry)
                expires_at = _as_utc(datetime.fromisoformat(str(pkg_row["expires_at"])))
                if decided_at >= expires_at:
                    conn.execute(
                        """
                        UPDATE approval_packages
                        SET invalidated = 1, invalidation_reason = 'expired'
                        WHERE package_hash = ?
                        """,
                        (package_hash,),
                    )
                    if self._audit_trail is not None:
                        self._audit_trail.append_event(
                            conn,
                            run_id=run_id,
                            tenant_id=current_approver.tenant_id,
                            branch_ids=run_branches,
                            stage="APPROVAL",
                            event_type="PACKAGE_EXPIRED",
                            actor_id=current_approver.user_id,
                            timestamp=decided_at,
                            payload={"package_hash": package_hash},
                        )
                    conn.commit()
                    raise ExecutionConflictError("Approval package has expired.")

                # 7. Verify legal state machine transition from AWAITING_APPROVAL
                current_status = RunStatus(run_row["status"])
                target_status = RunStatus.APPROVED if approved else RunStatus.REJECTED
                if (
                    current_status != RunStatus.AWAITING_APPROVAL
                    or not is_valid_run_transition(current_status, target_status)
                ):
                    raise ExecutionConflictError(
                        f"Run '{run_id}' in status '{current_status.value}' cannot accept "
                        f"approval decisions."
                    )

                decision_id = f"DEC-{uuid.uuid4().hex[:12].upper()}"
                conn.execute(
                    """
                    INSERT INTO approval_decisions (
                        decision_id, package_hash, run_id, approver_id, approved,
                        reason, approver_permission_version, decided_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        decision_id,
                        package_hash,
                        run_id,
                        current_approver.user_id,
                        1 if approved else 0,
                        cleaned_reason,
                        current_approver.permission_version,
                        decided_at.isoformat(),
                    ),
                )

                outcome_obj = RunOutcome.model_validate_json(run_row["outcome_json"])
                updated_outcome = outcome_obj.model_copy(update={"status": target_status})
                conn.execute(
                    """
                    UPDATE workflow_runs
                    SET status = ?, outcome_json = ?, updated_at = ?
                    WHERE run_id = ?
                    """,
                    (
                        target_status.value,
                        updated_outcome.canonical_json(),
                        decided_at.isoformat(),
                        run_id,
                    ),
                )

                if self._audit_trail is not None:
                    self._audit_trail.append_event(
                        conn,
                        run_id=run_id,
                        tenant_id=current_approver.tenant_id,
                        branch_ids=run_branches,
                        stage="APPROVAL",
                        event_type="APPROVAL_APPROVED" if approved else "APPROVAL_REJECTED",
                        actor_id=current_approver.user_id,
                        timestamp=decided_at,
                        payload={
                            "decision_id": decision_id,
                            "package_hash": package_hash,
                            "approved": approved,
                            "reason": cleaned_reason,
                            "approver_permission_version": current_approver.permission_version,
                        },
                    )

                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        finally:
            conn.close()

        return ApprovalDecision(
            decision_id=decision_id,
            package_hash=package_hash,
            approver_id=current_approver.user_id,
            approved=approved,
            reason=cleaned_reason,
            approver_permission_version=current_approver.permission_version,
            decided_at=decided_at,
        )
