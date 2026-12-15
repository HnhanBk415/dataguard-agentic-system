"""Policy model: scopes, rules and capabilities. Default deny."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class Effect(str, Enum):
    ALLOW = "allow"
    DENY = "deny"


class ArgConstraint(BaseModel):
    """Constraint on one tool argument, e.g. amount <= 5_000_000 or branch in [...]."""

    arg: str
    op: str  # "eq" | "in" | "le" | "ge" | "regex"
    value: Any


class PolicyRule(BaseModel):
    tool: str
    effect: Effect = Effect.ALLOW
    arg_constraints: list[ArgConstraint] = Field(default_factory=list)
    branches: list[str] | None = None  # None = no branch restriction
    requires_evidence: bool = False


class Scope(BaseModel):
    user_id: str
    roles: list[str] = Field(default_factory=list)
    branches: list[str] = Field(default_factory=list)


class Policy(BaseModel):
    """Effective, versioned policy for one task. Anything not allowed is denied."""

    policy_id: str
    version: int = 1
    task_id: str | None = None
    scope: Scope
    rules: list[PolicyRule] = Field(default_factory=list)


class Capability(BaseModel):
    """What a piece of data may be used for, tracked with its provenance."""

    readers: list[str] = Field(default_factory=list)
    allowed_uses: list[str] = Field(default_factory=list)  # e.g. "plan_args", "report"
    trusted: bool = False
