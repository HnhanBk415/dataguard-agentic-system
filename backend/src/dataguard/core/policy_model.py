"""Policy, principal, task scope, capability, SMT result, and decision contracts."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field, StrictInt, field_validator, model_validator

from .base import StrictModel
from .violation import Violation


class Role(StrEnum):
    REQUESTER = "requester"
    APPROVER = "approver"
    ADMIN = "admin"
    AUDITOR = "auditor"


class Effect(StrEnum):
    ALLOW = "allow"
    DENY = "deny"


class ArgOp(StrEnum):
    EQ = "eq"
    NEQ = "neq"
    IN = "in"
    NOT_IN = "not_in"
    LT = "lt"
    LE = "le"
    GT = "gt"
    GE = "ge"
    REGEX = "regex"


class EnforcementEvent(StrEnum):
    """Central runtime enforcement hooks called at engine boundaries."""

    BEFORE_READ = "BEFORE_READ"
    BEFORE_SIM_ACTION = "BEFORE_SIM_ACTION"
    AFTER_SIM_ACTION = "AFTER_SIM_ACTION"
    AFTER_SIM_PLAN = "AFTER_SIM_PLAN"
    BEFORE_COMMIT = "BEFORE_COMMIT"
    AFTER_REAL_ACTION = "AFTER_REAL_ACTION"
    BEFORE_TX_COMMIT = "BEFORE_TX_COMMIT"


class SmtStatus(StrEnum):
    SAT = "SAT"
    UNSAT = "UNSAT"
    UNKNOWN = "UNKNOWN"


class Principal(StrictModel):
    """Authenticated server-derived principal (never sourced from LLM or client body)."""

    user_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    roles: list[Role] = Field(min_length=1)
    branch_ids: list[str] = Field(min_length=1)
    permission_version: StrictInt = Field(ge=1)

    @field_validator("branch_ids")
    @classmethod
    def _unique_branches(cls, value: list[str]) -> list[str]:
        cleaned = [b.strip() for b in value if b.strip()]
        if not cleaned or len(cleaned) != len(set(cleaned)):
            raise ValueError("branch_ids must contain non-empty unique branch identifiers")
        return cleaned


class TaskGoal(StrictModel):
    """Backend-owned immutable business goal reference for a run."""

    goal_id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    required: bool = True
    target_entity_ids: list[str] = Field(default_factory=list)
    allow_partial: bool = False


class TaskScope(StrictModel):
    """Validated task scope resolved by the server (never broadened silently by LLM)."""

    task_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    branch_ids: list[str] = Field(min_length=1)
    date_start: datetime
    date_end_exclusive: datetime
    timezone: str = Field(default="Asia/Ho_Chi_Minh", min_length=1)
    purpose: str = Field(default="reconciliation", min_length=1)
    goals: list[TaskGoal] = Field(min_length=1)
    allow_partial_completion: bool = False

    @model_validator(mode="after")
    def _validate_scope(self) -> TaskScope:
        if self.date_start.tzinfo is None or self.date_end_exclusive.tzinfo is None:
            raise ValueError("date_start and date_end_exclusive must be timezone-aware")
        if self.date_start >= self.date_end_exclusive:
            raise ValueError("date_start must be strictly earlier than date_end_exclusive")
        if len(self.branch_ids) != len(set(self.branch_ids)):
            raise ValueError("branch_ids must be unique")
        goal_ids = [g.goal_id for g in self.goals]
        if len(goal_ids) != len(set(goal_ids)):
            raise ValueError("goal_ids must be unique")
        return self

    def validate_within_principal(self, principal: Principal) -> None:
        """Ensure requested task scope does not exceed server-authenticated principal scope."""
        if self.tenant_id != principal.tenant_id:
            raise ValueError("task scope tenant_id does not match authenticated principal")
        unauthorized = sorted(set(self.branch_ids) - set(principal.branch_ids))
        if unauthorized:
            raise ValueError(f"task scope branches exceed principal authority: {unauthorized}")


class ArgConstraint(StrictModel):
    """Typed constraint on a single tool argument."""

    arg: str = Field(min_length=1)
    op: ArgOp
    value: Any


class PolicyRule(StrictModel):
    """Single allow/deny rule inside the typed Policy DSL AST."""

    tool: str = Field(min_length=1)
    kind: str = Field(pattern="^(read|write)$")
    effect: Effect = Effect.ALLOW
    arg_constraints: list[ArgConstraint] = Field(default_factory=list)
    branches: list[str] | None = None
    requires_evidence: bool = False
    requires_approval: bool = True


class CumulativeBudget(StrictModel):
    """Plan-level cumulative limits enforced across simulation and commit (never relaxed)."""

    max_affected_records: StrictInt = Field(default=100, ge=1)
    max_gross_allocation_vnd: StrictInt = Field(default=50_000_000, ge=0)
    max_operations: StrictInt = Field(default=50, ge=1)


class EffectivePolicy(StrictModel):
    """Compiled effective policy (Enterprise ∩ User ∩ Task). Default deny; deny overrides."""

    policy_id: str = Field(min_length=1)
    version: StrictInt = Field(default=1, ge=1)
    policy_hash: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    task_id: str | None = None
    branch_ids: list[str] = Field(min_length=1)
    date_start: datetime | None = None
    date_end_exclusive: datetime | None = None
    default_effect: Effect = Effect.DENY
    rules: list[PolicyRule] = Field(default_factory=list)
    allowed_fields: dict[str, list[str]] = Field(default_factory=dict)
    protected_tables: list[str] = Field(
        default_factory=lambda: ["raw_sources", "source_records", "payments"]
    )
    budgets: CumulativeBudget = Field(default_factory=CumulativeBudget)


# Backwards-compatible alias for earlier drafts
Policy = EffectivePolicy


class Capability(StrictModel):
    """Server-issued capability tag attached to evidence/provenance records."""

    tenant_id: str = Field(min_length=1)
    task_id: str | None = None
    branch_scope: list[str] = Field(min_length=1)
    classification: str = Field(default="financial_data", min_length=1)
    allowed_uses: list[str] = Field(default_factory=lambda: ["reconciliation"])
    amount_bound_vnd: StrictInt | None = Field(default=None, ge=0)
    trusted: bool = False
    revoked: bool = False


class SmtComparisonResult(StrictModel):
    """Result of Z3 policy non-escalation check: SAT(child AND NOT parent) rejects."""

    status: SmtStatus
    witness: dict[str, Any] | None = None
    reason: str = Field(min_length=1)
    elapsed_ms: StrictInt = Field(ge=0)


class PolicyLayerInfo(StrictModel):
    """Human-readable layer contributing to the compiled effective policy (Figma 7.3)."""

    label: str = Field(min_length=1)
    value: str = Field(min_length=1)


class ActionDecision(StrictModel):
    """Per-action policy decision for step-by-step inspection (Figma 7.3)."""

    action_id: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    allowed: bool
    rule_id: str | None = None
    reason: str = ""
    capability: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)


class PolicyDecision(StrictModel):
    """Decision returned by the Policy Enforcement Engine at a runtime event boundary."""

    allowed: bool
    event: EnforcementEvent
    policy_version: str = Field(min_length=1)
    violations: list[Violation] = Field(default_factory=list)
    smt_result: SmtComparisonResult | None = None
    action_decisions: list[ActionDecision] = Field(default_factory=list)
    layers: list[PolicyLayerInfo] = Field(default_factory=list)
