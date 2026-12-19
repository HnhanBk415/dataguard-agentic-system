"""Typed HTTP request/response DTOs matching IMPLEMENTATION_PLAN §4 API contract."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, StrictInt

from dataguard.core.base import StrictModel
from dataguard.core.evidence import Evidence
from dataguard.core.execution import (
    CommitReceipt,
    DiscrepancyCaseSummary,
    RepairResult,
    RunOutcome,
    RunStatus,
    TraceEvent,
)
from dataguard.core.policy_model import Role, SmtComparisonResult
from dataguard.core.simulation import DiffType, RowChange
from dataguard.core.values import ValueProposal, ValueRules
from dataguard.core.violation import Violation


# --- Health ---
class EndpointReadiness(StrictModel):
    path: str
    owner: str
    planned_sprint: str
    status: Literal["ready", "not_implemented"]


class HealthResponse(StrictModel):
    status: Literal["ready", "degraded"]
    service: str
    api_prefix: str
    db_reachable: bool
    schema_version: str
    applied_migrations: list[str]
    timestamp: datetime
    endpoints: list[EndpointReadiness]


# --- Session (BE2 S1) ---
class SessionLoginRequest(StrictModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class SessionUserInfo(StrictModel):
    user_id: str
    username: str
    tenant_id: str
    roles: list[Role]
    branch_ids: list[str]
    permission_version: StrictInt = Field(ge=1)


class SessionLoginResponse(StrictModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime
    user: SessionUserInfo


# --- Imports & Mapping (BE1 S1) ---
class ImportUploadResponse(StrictModel):
    import_id: str
    filename: str
    source_type: Literal["csv", "xlsx", "sqlite"]
    file_sha256: str
    row_count: StrictInt = Field(ge=0)
    mapping_status: Literal["pending", "confirmed", "rejected"]
    warnings: list[str] = Field(default_factory=list)


class ImportMetadataResponse(StrictModel):
    import_id: str
    tenant_id: str
    source_type: Literal["csv", "xlsx", "sqlite"]
    filename: str
    file_sha256: str
    schema_variant: str
    mapping_version: StrictInt = Field(ge=1)
    mapping_status: Literal["pending", "confirmed", "rejected"]
    row_count: StrictInt = Field(ge=0)
    uploaded_by: str
    created_at: datetime


class ImportListItem(StrictModel):
    import_id: str
    filename: str
    source_type: Literal["csv", "xlsx", "sqlite"]
    row_count: StrictInt = Field(ge=0)
    uploaded_by: str
    mapping_status: Literal["pending", "confirmed", "rejected"]
    created_at: datetime


class ImportListResponse(StrictModel):
    items: list[ImportListItem]
    next_cursor: str | None = None


class ColumnMappingProposal(StrictModel):
    canonical_field: str = Field(min_length=1)
    source_column: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    ambiguous: bool = False


class ImportSchemaPreviewResponse(StrictModel):
    import_id: str
    source_version: StrictInt = Field(ge=1)
    detected_columns: list[str]
    sample_rows: list[dict[str, Any]]
    proposed_mapping: list[ColumnMappingProposal]
    warnings: list[str] = Field(default_factory=list)
    warnings_by_column: dict[str, list[str]] = Field(default_factory=dict)
    canonical_fields: list[str] = Field(default_factory=list)
    table_name: str | None = None
    header_row: StrictInt = Field(default=1, ge=1)
    value_proposal: ValueProposal | None = None


class ConfirmMappingRequest(StrictModel):
    source_version: StrictInt = Field(ge=1)
    schema_variant: str = Field(min_length=1)
    entity: Literal["orders", "payments", "settlement_records"]
    column_mapping: dict[str, str] = Field(min_length=1)
    ignored_columns: list[str] = Field(default_factory=list)
    value_rules: ValueRules | None = None


class RejectMappingRequest(StrictModel):
    reason: str = Field(min_length=1)


class RejectMappingResponse(StrictModel):
    import_id: str
    mapping_status: Literal["rejected"]
    reason: str
    rejected_by: str
    rejected_at: datetime


class ConfirmMappingResponse(StrictModel):
    import_id: str
    mapping_version: StrictInt = Field(ge=1)
    mapping_status: Literal["confirmed"]
    confirmed_by: str
    confirmed_at: datetime


# --- Rules Validation (BE2 S3) ---
class RuleValidationRequest(StrictModel):
    rule_id: str = Field(min_length=1)
    timing: Literal["ALWAYS", "AT_END"]
    severity: Literal["HARD", "SOFT"]
    expression_ast: dict[str, Any] | None = None
    expression_text: str | None = None
    expression: str | None = None
    description: str = Field(min_length=1)


class RuleValidationResponse(StrictModel):
    valid: bool
    activated: Literal[False] = False
    errors: list[str] = Field(default_factory=list)


# --- Runs, Retry, Trace (BE4 S2/S3) ---
class CreateRunRequest(StrictModel):
    query: str = Field(min_length=1)
    import_ids: list[str] = Field(default_factory=list)
    intake_session_id: str | None = None
    branch_ids: list[str] = Field(min_length=1)
    date_start: datetime
    date_end_exclusive: datetime
    allow_partial_completion: bool = False


class CreateRunResponse(StrictModel):
    run_id: str
    status: RunStatus
    revision: StrictInt = Field(ge=0)
    parent_run_id: str | None = None


class ApprovalInfo(StrictModel):
    approver_id: str
    decided_at: datetime
    expires_at: datetime


class RunDetailResponse(RunOutcome):
    created_by: str
    created_at: datetime
    branch_ids: list[str]
    original_query: str | None = None
    date_start: str | None = None
    date_end: str | None = None
    approval: ApprovalInfo | None = None
    allocated_vnd: int | None = None
    unresolved_vnd: int | None = None
    data_version: int | None = None
    policy_version: str | None = None
    clarifications: list[dict] = Field(default_factory=list)


class RunListItem(StrictModel):
    run_id: str
    title: str
    status: RunStatus
    created_by: str
    created_at: datetime
    change_count: StrictInt | None = None
    allocated_vnd: int | None = None


class RunListResponse(StrictModel):
    items: list[RunListItem]
    next_cursor: str | None = None


class RetryRunResponse(StrictModel):
    run_id: str
    parent_run_id: str
    status: RunStatus


class RunTraceResponse(StrictModel):
    run_id: str
    status: RunStatus
    events: list[TraceEvent] = Field(default_factory=list)
    violations: list[Violation] = Field(default_factory=list)
    smt_results: list[SmtComparisonResult] = Field(default_factory=list)
    repairs: list[RepairResult] = Field(default_factory=list)


# --- Cases, Evidence, Confirmed Matching (BE1 S2/S3) ---
class RunCasesResponse(StrictModel):
    run_id: str
    cases: list[DiscrepancyCaseSummary] = Field(default_factory=list)


class RunEvidenceResponse(StrictModel):
    run_id: str
    evidence: Evidence


class MatchCandidateItem(StrictModel):
    candidate_id: str = Field(min_length=1)
    order_id: str = Field(min_length=1)
    payment_id: str | None = None
    amount_vnd: StrictInt = Field(ge=0)
    reason: str = Field(min_length=1)
    version: StrictInt = Field(ge=1)


class CaseCandidatesResponse(StrictModel):
    run_id: str
    case_id: str
    amount_vnd: StrictInt = Field(default=0, ge=0)
    expected_version: StrictInt = Field(default=1, ge=1)
    candidates: list[MatchCandidateItem] = Field(default_factory=list)


class ConfirmMatchRequest(StrictModel):
    candidate_id: str = Field(min_length=1)
    decision: Literal["confirm", "reject"]
    expected_version: StrictInt = Field(ge=1)
    reason: str = ""


class ConfirmMatchResponse(StrictModel):
    run_id: str
    candidate_id: str
    decision: Literal["confirm", "reject"]
    evidence_id: str | None = None
    new_run_id: str | None = None


# --- Approval & Commit (BE2 S2) ---
class ApprovalDecisionRequest(StrictModel):
    package_hash: str = Field(min_length=1)
    approved: bool
    reason: str = ""


class ApprovalDecisionResponse(StrictModel):
    run_id: str
    package_hash: str
    status: RunStatus
    approved: bool
    approver_id: str
    decided_at: datetime
    expires_at: datetime | None = None


class CommitRunRequest(StrictModel):
    package_hash: str = Field(min_length=1)


class DriftFieldChange(StrictModel):
    table: str = Field(min_length=1)
    pk: str = ""
    field: str = Field(min_length=1)
    at_approval: Any = None
    current: Any = None


class CommitStepItem(StrictModel):
    step: str = Field(min_length=1)
    label: str = Field(min_length=1)
    passed: bool = True


class CommitRunResponse(StrictModel):
    run_id: str
    status: RunStatus
    receipt: CommitReceipt | None = None
    drift_detected: bool = False
    rolled_back: bool = False
    reason: str | None = None
    commit_steps: list[CommitStepItem] = Field(default_factory=list)
    drift_changes: list[DriftFieldChange] = Field(default_factory=list)


# --- Plan Diff (BE3 S2) ---
class PlanDiffResponse(StrictModel):
    run_id: str
    revision: StrictInt = Field(ge=0)
    diff_type: DiffType
    verified: bool
    changes: list[RowChange] = Field(default_factory=list)


# --- Report (BE1 S2) ---
class ReportTimelineItem(StrictModel):
    at: datetime
    actor: str = Field(min_length=1)
    stage: str = Field(min_length=1)
    label: str = Field(min_length=1)


class ReportResponse(StrictModel):
    run_id: str
    format: Literal["json", "markdown"]
    basis: Literal["COMMITTED", "SIMULATED_ONLY"]
    status: RunStatus
    total_orders_vnd: StrictInt = Field(ge=0)
    total_allocated_vnd: StrictInt = Field(ge=0)
    total_unresolved_vnd: StrictInt = Field(ge=0)
    unresolved_cases: list[DiscrepancyCaseSummary] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    markdown: str | None = None
    receipt: CommitReceipt | None = None
    branch_ids: list[str] = Field(default_factory=list)
    plan_revision: int | None = None
    files: list[str] = Field(default_factory=list)
    timeline: list[ReportTimelineItem] = Field(default_factory=list)


# --- Audit (BE2 S2) ---
class RunAuditResponse(StrictModel):
    run_id: str
    chain_valid: bool
    events: list[TraceEvent] = Field(default_factory=list)
    receipt: CommitReceipt | None = None
