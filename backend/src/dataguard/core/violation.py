"""Structured violations emitted by schema, policy, simulation, verification, and commit stages."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, StrictInt

from .base import StrictModel


class EditOp(StrEnum):
    """Five mandatory EPCR plan repair operators."""

    REMOVE = "REMOVE"
    REPLACE = "REPLACE"
    ADJUST = "ADJUST"
    DEFER = "DEFER"
    SPLIT = "SPLIT"


class ViolationStage(StrEnum):
    SCHEMA = "SCHEMA"
    POLICY = "POLICY"
    PROVENANCE = "PROVENANCE"
    SIMULATION = "SIMULATION"
    VERIFICATION = "VERIFICATION"
    COMMIT = "COMMIT"


class ViolationSeverity(StrEnum):
    HARD = "HARD"
    SOFT = "SOFT"


class BaselineDelta(StrEnum):
    """Comparison of a keyed violation against baseline snapshot state."""

    NEW = "NEW"
    WORSENED = "WORSENED"
    UNCHANGED = "UNCHANGED"
    RESOLVED = "RESOLVED"


class ViolationCode(StrEnum):
    # Schema / structure
    INVALID_PLAN_SCHEMA = "INVALID_PLAN_SCHEMA"
    CYCLIC_DEPENDENCY = "CYCLIC_DEPENDENCY"
    UNKNOWN_TOOL = "UNKNOWN_TOOL"
    INVALID_ARGUMENTS = "INVALID_ARGUMENTS"
    # Policy / SMT / Provenance / Budgets
    UNAUTHORIZED_TOOL = "UNAUTHORIZED_TOOL"
    ARG_OUT_OF_SCOPE = "ARG_OUT_OF_SCOPE"
    BRANCH_OUT_OF_SCOPE = "BRANCH_OUT_OF_SCOPE"
    TENANT_OUT_OF_SCOPE = "TENANT_OUT_OF_SCOPE"
    DATE_OUT_OF_SCOPE = "DATE_OUT_OF_SCOPE"
    PROTECTED_TABLE_WRITE = "PROTECTED_TABLE_WRITE"
    POLICY_ESCALATION_REJECTED = "POLICY_ESCALATION_REJECTED"
    POLICY_SMT_UNKNOWN = "POLICY_SMT_UNKNOWN"
    MISSING_EVIDENCE = "MISSING_EVIDENCE"
    INELIGIBLE_EVIDENCE = "INELIGIBLE_EVIDENCE"
    PROVENANCE_VIOLATION = "PROVENANCE_VIOLATION"
    CAPABILITY_DENIED = "CAPABILITY_DENIED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    # Simulation / Verification / Business invariants
    PRECONDITION_FAILED = "PRECONDITION_FAILED"
    POSTCONDITION_FAILED = "POSTCONDITION_FAILED"
    ALWAYS_INVARIANT_FAILED = "ALWAYS_INVARIANT_FAILED"
    AT_END_INVARIANT_FAILED = "AT_END_INVARIANT_FAILED"
    PAYMENT_OVER_ALLOCATED = "PAYMENT_OVER_ALLOCATED"
    ORDER_OVER_ALLOCATED = "ORDER_OVER_ALLOCATED"
    PAYMENT_NOT_CONFIRMED = "PAYMENT_NOT_CONFIRMED"
    INVALID_STATUS_TRANSITION = "INVALID_STATUS_TRANSITION"
    UNDECLARED_SIDE_EFFECT = "UNDECLARED_SIDE_EFFECT"
    GOAL_NOT_MET = "GOAL_NOT_MET"
    HANDLER_EXCEPTION = "HANDLER_EXCEPTION"
    # Approval / Commit / Drift
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    STATE_DRIFT_DETECTED = "STATE_DRIFT_DETECTED"
    DIFF_MISMATCH_ROLLBACK = "DIFF_MISMATCH_ROLLBACK"


class Violation(StrictModel):
    """Scope-sanitized violation record consumed by EPCR, audit, and API responses."""

    code: ViolationCode
    stage: ViolationStage
    severity: ViolationSeverity = ViolationSeverity.HARD
    action_id: str | None = None
    rule_id: str = Field(min_length=1)
    resource_keys: list[str] = Field(default_factory=list)
    magnitude: StrictInt | None = None
    baseline_delta: BaselineDelta = BaselineDelta.NEW
    repairable: bool = True
    allowed_repair_ops: list[EditOp] = Field(default_factory=list)
    sanitized_detail: str = Field(min_length=1)
    evidence_ids: list[str] = Field(default_factory=list)
