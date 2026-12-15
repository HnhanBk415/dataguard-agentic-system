"""Structured violations emitted by the policy and simulation engines, consumed by EPCR."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ViolationSource(str, Enum):
    POLICY = "policy"
    SIMULATION = "simulation"


class ViolationType(str, Enum):
    UNAUTHORIZED_TOOL = "unauthorized_tool"
    ARG_OUT_OF_SCOPE = "arg_out_of_scope"
    BRANCH_OUT_OF_SCOPE = "branch_out_of_scope"
    MISSING_EVIDENCE = "missing_evidence"
    PROVENANCE_VIOLATION = "provenance_violation"
    PRECONDITION_FAILED = "precondition_failed"
    POSTCONDITION_FAILED = "postcondition_failed"
    INVARIANT_FAILED = "invariant_failed"
    GOAL_NOT_MET = "goal_not_met"
    HANDLER_EXCEPTION = "handler_exception"


class Violation(BaseModel):
    source: ViolationSource
    type: ViolationType
    action_id: str | None = None
    message: str
    repairable: bool = True
    details: dict[str, Any] = Field(default_factory=dict)
    evidence_ids: list[str] = Field(default_factory=list)
