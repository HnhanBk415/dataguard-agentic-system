"""Stateful simulation results, row-level diffs, read dependencies, and trace steps."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field, StrictInt, model_validator

from .base import StrictModel, utc_now
from .contracts import ResourceFootprint
from .violation import Violation


class DiffType(StrEnum):
    PREDICTED = "PREDICTED"
    COMMITTED = "COMMITTED"


class RowChangeOp(StrEnum):
    INSERT = "INSERT"
    UPDATE = "UPDATE"
    DELETE = "DELETE"


class RowChange(StrictModel):
    """Exact before-after change for a single database row (including induced effects)."""

    table: str = Field(min_length=1)
    pk: str = Field(min_length=1)
    op: RowChangeOp
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    changed_fields: list[str] = Field(default_factory=list)
    induced: bool = False
    action_id: str | None = None


class ReadDependency(StrictModel):
    """Read set and predicate fingerprint tracked during simulation for drift revalidation."""

    table: str = Field(min_length=1)
    predicate_key: str = Field(min_length=1)
    record_ids: list[str] = Field(default_factory=list)
    row_count: StrictInt = Field(ge=0)
    fingerprint: str = Field(min_length=1)


class ResourceEffect(StrictModel):
    """Cumulative resource balance transition recorded after an action (Figma 7.4/7.6)."""

    resource: str = Field(min_length=1)
    before_vnd: StrictInt = Field(ge=0)
    delta_vnd: StrictInt
    after_vnd: StrictInt = Field(ge=0)
    limit_vnd: StrictInt = Field(ge=0)
    remaining_vnd: StrictInt


class ActionTraceStep(StrictModel):
    """Execution and verification trace for one action inside the sandbox."""

    action_id: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    order_index: StrictInt = Field(ge=0)
    status: str = Field(pattern="^(PASSED|FAILED|SKIPPED|WAITING_HUMAN)$")
    pre_checks_passed: bool
    post_checks_passed: bool
    always_invariants_passed: bool
    row_changes_count: StrictInt = Field(default=0, ge=0)
    violations: list[Violation] = Field(default_factory=list)
    resource_effects: list[ResourceEffect] = Field(default_factory=list)


class SimulationResult(StrictModel):
    """Outcome of running a Plan DAG on an isolated SQLite snapshot."""

    verified: bool
    plan_id: str = Field(min_length=1)
    revision: StrictInt = Field(ge=0)
    diff_type: DiffType = DiffType.PREDICTED
    violations: list[Violation] = Field(default_factory=list)
    trace: list[ActionTraceStep] = Field(default_factory=list)
    diff: list[RowChange] = Field(default_factory=list)
    read_dependencies: list[ReadDependency] = Field(default_factory=list)
    resource_footprints: dict[str, ResourceFootprint] = Field(default_factory=dict)
    snapshot_id: str = Field(min_length=1)
    data_version: StrictInt = Field(ge=0)
    simulated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _enforce_no_approvable_diff_on_fail(self) -> SimulationResult:
        if not self.verified and self.diff:
            raise ValueError("failed simulation must return an empty diff (no approvable diff)")
        return self
