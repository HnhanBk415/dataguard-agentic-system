"""Plan DAG: actions, dependencies and plan revisions."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, model_validator


class ActionKind(str, Enum):
    READ = "read"
    WRITE = "write"


class Action(BaseModel):
    """One step of a plan: a typed tool call with explicit dependencies."""

    id: str
    tool: str
    kind: ActionKind
    args: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    rationale: str = ""


class Plan(BaseModel):
    """A structured plan DAG produced by the planner or by EPCR."""

    plan_id: str
    task_id: str
    revision: int = 0
    goal: str
    actions: list[Action]

    @model_validator(mode="after")
    def _check_dag(self) -> "Plan":
        ids = [a.id for a in self.actions]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate action ids")
        known = set(ids)
        for a in self.actions:
            missing = set(a.depends_on) - known
            if missing:
                raise ValueError(f"action {a.id} depends on unknown {sorted(missing)}")
        self.topological_order()  # raises on cycle
        return self

    def topological_order(self) -> list[Action]:
        by_id = {a.id: a for a in self.actions}
        indeg = {a.id: len(a.depends_on) for a in self.actions}
        ready = [i for i, d in indeg.items() if d == 0]
        order: list[Action] = []
        while ready:
            cur = ready.pop(0)
            order.append(by_id[cur])
            for a in self.actions:
                if cur in a.depends_on:
                    indeg[a.id] -= 1
                    if indeg[a.id] == 0:
                        ready.append(a.id)
        if len(order) != len(self.actions):
            raise ValueError("plan contains a dependency cycle")
        return order


class EditOp(str, Enum):
    REMOVE = "REMOVE"
    REPLACE = "REPLACE"
    ADJUST = "ADJUST"
    DEFER = "DEFER"
    SPLIT = "SPLIT"


class PlanEdit(BaseModel):
    """A single EPCR edit applied to produce a new plan revision."""

    op: EditOp
    target_action_id: str
    replacement: list[Action] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    cost: float = 0.0
