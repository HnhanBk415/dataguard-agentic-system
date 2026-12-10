"""Tool contracts: typed arguments, preconditions and postconditions."""

from __future__ import annotations

from pydantic import BaseModel, Field

from .plan import ActionKind


class Condition(BaseModel):
    """A declarative condition checked against sandbox state.

    `expr` is a rule expression evaluated by the simulation verifier
    (format to be decided: SQL predicate or small DSL).
    """

    name: str
    expr: str
    description: str = ""


class ToolContract(BaseModel):
    tool: str
    kind: ActionKind
    args_schema: dict = Field(default_factory=dict)  # JSON Schema
    preconditions: list[Condition] = Field(default_factory=list)
    postconditions: list[Condition] = Field(default_factory=list)
    touches_tables: list[str] = Field(default_factory=list)
