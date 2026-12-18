"""Plan DAG, strict typed write tool arguments, atomic groups, and EPCR plan edits."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, StrictInt, model_validator

from .base import StrictModel, VersionStamp, sha256_canonical
from .violation import EditOp

MAX_ACTIONS_PER_PLAN = 200


class ActionKind(StrEnum):
    READ = "read"
    WRITE = "write"


class ReadToolName(StrEnum):
    """Seven mandatory scoped MCP read tools."""

    INSPECT_SCHEMA = "inspect_schema"
    SEARCH_ORDERS = "search_orders"
    SEARCH_PAYMENTS = "search_payments"
    RECONCILE_RECORDS = "reconcile_records"
    GET_RECORD_EVIDENCE = "get_record_evidence"
    GET_BUSINESS_RULES = "get_business_rules"
    GENERATE_RECONCILIATION_REPORT = "generate_reconciliation_report"


class WriteToolName(StrEnum):
    """Typed write proposal tools (private handlers only)."""

    ALLOCATE_PAYMENT = "allocate_payment"
    UPDATE_PAYMENT_STATUS = "update_payment_status"
    LINK_SOURCE_RECORD = "link_source_record"
    CREATE_REVIEW_CASE = "create_review_case"
    MARK_DUPLICATE = "mark_duplicate"
    FIX_BRANCH = "fix_branch"


class OrderPaymentStatus(StrEnum):
    PENDING = "Pending"
    PARTIAL = "Partial"
    PAID = "Paid"
    REVIEW = "Review"
    REVERSED = "Reversed"


class AllocatePaymentArgs(StrictModel):
    payment_id: str = Field(min_length=1)
    order_id: str = Field(min_length=1)
    amount_vnd: StrictInt = Field(gt=0)


class UpdatePaymentStatusArgs(StrictModel):
    order_id: str = Field(min_length=1)
    status: OrderPaymentStatus


class LinkSourceRecordArgs(StrictModel):
    source_record_id: str = Field(min_length=1)
    payment_id: str = Field(min_length=1)


class CreateReviewCaseArgs(StrictModel):
    order_id: str | None = None
    payment_id: str | None = None
    reason_code: str = Field(min_length=1)

    @model_validator(mode="after")
    def _require_target(self) -> CreateReviewCaseArgs:
        if not self.order_id and not self.payment_id:
            raise ValueError("create_review_case requires at least order_id or payment_id")
        return self


class MarkDuplicateArgs(StrictModel):
    payment_id: str = Field(min_length=1)
    duplicate_of: str = Field(min_length=1)


class FixBranchArgs(StrictModel):
    order_id: str = Field(min_length=1)
    branch_id: str = Field(min_length=1)


WRITE_ARGS_MODELS: dict[WriteToolName, type[StrictModel]] = {
    WriteToolName.ALLOCATE_PAYMENT: AllocatePaymentArgs,
    WriteToolName.UPDATE_PAYMENT_STATUS: UpdatePaymentStatusArgs,
    WriteToolName.LINK_SOURCE_RECORD: LinkSourceRecordArgs,
    WriteToolName.CREATE_REVIEW_CASE: CreateReviewCaseArgs,
    WriteToolName.MARK_DUPLICATE: MarkDuplicateArgs,
    WriteToolName.FIX_BRANCH: FixBranchArgs,
}


class PlanStepLine(StrictModel):
    """Sub-line inside a grouped PlanStep (e.g. each allocation under P100)."""

    action_id: str = Field(min_length=1)
    target: str = ""
    amount_vnd: StrictInt | None = None
    evidence_id: str | None = None


class PlanStep(StrictModel):
    """Human-readable step projected from Plan DAG and atomic groups (Figma 7.2/7.4)."""

    number: StrictInt = Field(ge=1)
    title: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    target: str = ""
    change: str = ""
    basis: str = ""
    depends_on: list[StrictInt] = Field(default_factory=list)
    action_ids: list[str] = Field(default_factory=list)
    lines: list[PlanStepLine] = Field(default_factory=list)


class Action(StrictModel):
    """One strictly validated step in a Plan DAG."""

    action_id: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    kind: ActionKind
    args: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    goal_ids: list[str] = Field(default_factory=list)
    optional: bool = False
    rationale: str = ""

    @model_validator(mode="after")
    def _validate_tool_and_args(self) -> Action:
        if len(self.depends_on) != len(set(self.depends_on)):
            raise ValueError(f"action {self.action_id} has duplicate depends_on entries")
        if self.action_id in self.depends_on:
            raise ValueError(f"action {self.action_id} cannot depend on itself")

        if self.kind == ActionKind.READ:
            try:
                ReadToolName(self.tool)
            except ValueError as exc:
                raise ValueError(f"unknown read tool: {self.tool}") from exc
        else:
            try:
                write_tool = WriteToolName(self.tool)
            except ValueError as exc:
                raise ValueError(f"unknown or unsupported write tool: {self.tool}") from exc
            args_model = WRITE_ARGS_MODELS[write_tool]
            validated = args_model.model_validate(self.args)
            self.args = validated.model_dump(mode="python")
        return self


class AtomicGroup(StrictModel):
    """Group of actions that must succeed or be deferred/removed together."""

    group_id: str = Field(min_length=1)
    action_ids: list[str] = Field(min_length=1)


class Plan(StrictModel):
    """Structured acyclic Plan DAG produced by the planner, EPCR, or controlled fixture."""

    plan_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    revision: StrictInt = Field(default=0, ge=0)
    goal_refs: list[str] = Field(min_length=1)
    actions: list[Action] = Field(default_factory=list, max_length=MAX_ACTIONS_PER_PLAN)
    atomic_groups: list[AtomicGroup] = Field(default_factory=list)
    trusted_context_ref: str | None = None
    versions: VersionStamp | None = None
    source: Literal["planner", "epcr", "controlled_fault_fixture"] = "planner"

    @model_validator(mode="after")
    def _check_dag(self) -> Plan:
        ids = [a.action_id for a in self.actions]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate action_ids in plan")
        known = set(ids)
        for action in self.actions:
            missing = set(action.depends_on) - known
            if missing:
                raise ValueError(f"action {action.action_id} depends on unknown {sorted(missing)}")
        group_ids = [g.group_id for g in self.atomic_groups]
        if len(group_ids) != len(set(group_ids)):
            raise ValueError("duplicate atomic_group group_ids in plan")
        for group in self.atomic_groups:
            unknown_members = set(group.action_ids) - known
            if unknown_members:
                raise ValueError(
                    f"atomic_group {group.group_id} references unknown {sorted(unknown_members)}"
                )
        self.topological_order()
        return self

    def topological_order(self) -> list[Action]:
        """Return deterministic topological order (Kahn's algorithm, stable by action_id)."""
        by_id = {a.action_id: a for a in self.actions}
        indeg = {a.action_id: len(a.depends_on) for a in self.actions}
        children: dict[str, list[str]] = {a.action_id: [] for a in self.actions}
        for action in self.actions:
            for dep in action.depends_on:
                children[dep].append(action.action_id)

        ready = sorted(aid for aid, degree in indeg.items() if degree == 0)
        order: list[Action] = []
        while ready:
            current = ready.pop(0)
            order.append(by_id[current])
            for nxt in children[current]:
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    ready.append(nxt)
            ready.sort()

        if len(order) != len(self.actions):
            raise ValueError("plan contains a dependency cycle")
        return order

    def content_hash(self) -> str:
        """Deterministic hash of plan structure excluding revision (for repair loop detection)."""
        canonical_actions = [a.model_dump(mode="json") for a in self.topological_order()]
        payload = {
            "task_id": self.task_id,
            "goal_refs": sorted(self.goal_refs),
            "actions": canonical_actions,
            "atomic_groups": [g.model_dump(mode="json") for g in self.atomic_groups],
        }
        return sha256_canonical(payload)


class PlanEdit(StrictModel):
    """Single EPCR edit applied to produce a new plan revision."""

    op: EditOp
    target_action_id: str = Field(min_length=1)
    replacement_actions: list[Action] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=1)
    cost: StrictInt = Field(default=1, ge=0)
