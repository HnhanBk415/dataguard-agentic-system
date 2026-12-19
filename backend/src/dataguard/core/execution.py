"""Run lifecycle states, approval packages, receipts, EPCR repair results, and audit traces."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field, StrictInt

from .base import StrictModel, VersionStamp, utc_now
from .plan import Plan, PlanEdit
from .simulation import RowChange
from .violation import EditOp, Violation


class RunStatus(StrEnum):
    """Twelve canonical run lifecycle states (IMPLEMENTATION_PLAN §4)."""

    PREPARING = "PREPARING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    APPROVED = "APPROVED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    SAFE_STOP = "SAFE_STOP"
    NOTHING_TO_DO = "NOTHING_TO_DO"
    REJECTED = "REJECTED"
    DRIFTED = "DRIFTED"
    ROLLED_BACK = "ROLLED_BACK"
    COMMITTED = "COMMITTED"
    PARTIAL_COMPLETED = "PARTIAL_COMPLETED"
    FAILED = "FAILED"


ALLOWED_RUN_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.PREPARING: frozenset(
        {
            RunStatus.AWAITING_APPROVAL,
            RunStatus.NEEDS_REVIEW,
            RunStatus.SAFE_STOP,
            RunStatus.NOTHING_TO_DO,
            RunStatus.FAILED,
        }
    ),
    RunStatus.AWAITING_APPROVAL: frozenset(
        {
            RunStatus.APPROVED,
            RunStatus.REJECTED,
            RunStatus.DRIFTED,
            RunStatus.SAFE_STOP,
        }
    ),
    RunStatus.APPROVED: frozenset(
        {
            RunStatus.COMMITTED,
            RunStatus.PARTIAL_COMPLETED,
            RunStatus.DRIFTED,
            RunStatus.ROLLED_BACK,
            RunStatus.FAILED,
        }
    ),
    RunStatus.NEEDS_REVIEW: frozenset(),
    RunStatus.SAFE_STOP: frozenset(),
    RunStatus.NOTHING_TO_DO: frozenset(),
    RunStatus.REJECTED: frozenset(),
    RunStatus.DRIFTED: frozenset(),
    RunStatus.ROLLED_BACK: frozenset(),
    RunStatus.COMMITTED: frozenset(),
    RunStatus.PARTIAL_COMPLETED: frozenset(),
    RunStatus.FAILED: frozenset(),
}


def is_valid_run_transition(current: RunStatus, target: RunStatus) -> bool:
    """Return True iff moving from current to target is permitted by the run state machine."""
    return target in ALLOWED_RUN_TRANSITIONS[current]


class ApprovalPackage(StrictModel):
    """Pre-approval canonical package binding plan, diff, versions, and scope (no decision)."""

    package_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    revision: StrictInt = Field(ge=0)
    package_hash: str = Field(min_length=1)
    plan_hash: str = Field(min_length=1)
    diff_hash: str = Field(min_length=1)
    read_deps_hash: str = Field(min_length=1)
    goal_refs: list[str] = Field(min_length=1)
    requester_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    branch_ids: list[str] = Field(min_length=1)
    versions: VersionStamp
    db_identity: str = Field(min_length=1)
    simulated_at: datetime
    expires_at: datetime
    created_at: datetime = Field(default_factory=utc_now)


class ApprovalDecision(StrictModel):
    """Separate post-package human decision bound to exact package_hash and approver."""

    decision_id: str = Field(min_length=1)
    package_hash: str = Field(min_length=1)
    approver_id: str = Field(min_length=1)
    approved: bool
    reason: str = ""
    approver_permission_version: StrictInt = Field(ge=1)
    decided_at: datetime = Field(default_factory=utc_now)


class CommitReceipt(StrictModel):
    """Authoritative transactional receipt persisted on commit."""

    receipt_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    package_hash: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    committed_by: str = Field(min_length=1)
    committed_at: datetime = Field(default_factory=utc_now)
    data_version_before: StrictInt = Field(ge=0)
    data_version_after: StrictInt = Field(ge=0)
    committed_diff: list[RowChange] = Field(default_factory=list)
    status: RunStatus
    audit_head_hash: str = Field(min_length=1)


class SolverStatus(StrEnum):
    OPTIMAL = "OPTIMAL"
    FEASIBLE = "FEASIBLE"
    UNSAT = "UNSAT"
    UNKNOWN = "UNKNOWN"
    TIMEOUT = "TIMEOUT"
    SKIPPED = "SKIPPED"


class RepairCandidateSummary(StrictModel):
    """Candidate evaluated by EPCR solver with selection/rejection rationale (Figma 7.5)."""

    label: str = Field(min_length=1)
    op: EditOp | None = None
    edits: list[PlanEdit] = Field(default_factory=list)
    orders_fully_paid: StrictInt = Field(default=0, ge=0)
    total_target_orders: StrictInt = Field(default=0, ge=0)
    feasible: bool = False
    selected: bool = False
    rejection_reason: str | None = None


class RepairResult(StrictModel):
    """Structured EPCR solver outcome and applied edits for one recovery attempt."""

    status: SolverStatus
    original_revision: StrictInt = Field(ge=0)
    repaired_revision: StrictInt | None = Field(default=None, ge=0)
    edits: list[PlanEdit] = Field(default_factory=list)
    remaining_violations: list[Violation] = Field(default_factory=list)
    attempts: StrictInt = Field(default=1, ge=0)
    elapsed_ms: StrictInt = Field(default=0, ge=0)
    reason: str = Field(min_length=1)
    repaired_plan: Plan | None = None
    candidates: list[RepairCandidateSummary] = Field(default_factory=list)
    chosen_index: StrictInt | None = None
    solver_name: str = "z3.Optimize"
    hard_goals_preserved: bool = True
    invariants_preserved: bool = True


class RunStageInfo(StrictModel):
    """Run lifecycle stage milestone displayed on the 4-step/6-step header (Figma 4.4)."""

    name: str = Field(min_length=1)
    label: str = Field(min_length=1)
    status: str = Field(min_length=1)
    actor: str | None = None
    at: datetime | None = None


class TraceEvent(StrictModel):
    """Scoped canonical trace / hash-chain audit event."""

    event_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    seq: StrictInt = Field(ge=1)
    stage: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    timestamp: datetime = Field(default_factory=utc_now)
    payload: dict[str, Any] = Field(default_factory=dict)
    prev_hash: str | None = None
    event_hash: str | None = None


class DiscrepancyCaseSummary(StrictModel):
    """Scoped discrepancy case exposed on run and cases endpoints."""

    case_id: str = Field(min_length=1)
    branch_id: str = Field(min_length=1)
    discrepancy_type: str = Field(min_length=1)
    order_id: str | None = None
    order_ids: list[str] = Field(default_factory=list)
    payment_id: str | None = None
    amount_vnd: StrictInt = Field(ge=0)
    evidence_ids: list[str] = Field(default_factory=list)
    status: str = Field(min_length=1)


class RunOutcome(StrictModel):
    """Unified run detail contract shared across harness, API, and frontend."""

    run_id: str = Field(min_length=1)
    parent_run_id: str | None = None
    status: RunStatus
    revision: StrictInt = Field(default=0, ge=0)
    plan: Plan | None = None
    cases: list[DiscrepancyCaseSummary] = Field(default_factory=list)
    violations: list[Violation] = Field(default_factory=list)
    trace: list[TraceEvent] = Field(default_factory=list)
    diff: list[RowChange] = Field(default_factory=list)
    repairs: list[RepairResult] = Field(default_factory=list)
    package_hash: str | None = None
    receipt: CommitReceipt | None = None
    unresolved_goals: list[str] = Field(default_factory=list)
    # Orders that can be settled but did not fit this plan; a following run takes them.
    remaining_order_count: StrictInt = Field(default=0, ge=0)
    stages: list[RunStageInfo] = Field(default_factory=list)
    clarifications: list[dict[str, Any]] = Field(default_factory=list)
