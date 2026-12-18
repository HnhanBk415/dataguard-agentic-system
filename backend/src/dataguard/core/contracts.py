"""Backend-owned tool contract metadata and resource footprint schemas."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from .base import StrictModel
from .plan import ActionKind, ReadToolName, WriteToolName
from .violation import EditOp


class InvariantTiming(StrEnum):
    ALWAYS = "ALWAYS"
    AT_END = "AT_END"


class ConditionRef(StrictModel):
    """Declarative reference to a backend-registered predicate (never LLM-supplied SQL)."""

    condition_id: str = Field(min_length=1)
    timing: InvariantTiming = InvariantTiming.ALWAYS
    description: str = ""


class ResourceFootprint(StrictModel):
    """Tables, fields, and domain entity keys touched by an action or plan component."""

    tables_read: list[str] = Field(default_factory=list)
    tables_written: list[str] = Field(default_factory=list)
    fields_written: dict[str, list[str]] = Field(default_factory=dict)
    payment_ids: list[str] = Field(default_factory=list)
    order_ids: list[str] = Field(default_factory=list)
    record_keys: list[str] = Field(default_factory=list)
    induced_tables: list[str] = Field(default_factory=list)


class ToolDisplayMeta(StrictModel):
    """Backend-owned display templates for plan/diff UI rendering (no FE hardcoding)."""

    step_title: str = Field(min_length=1)
    change_template: str = ""


class ToolRepairMeta(StrictModel):
    """Backend-owned repair metadata guiding EPCR candidate generation."""

    adjustable_args: list[str] = Field(default_factory=list)
    replaceable_with: list[str] = Field(default_factory=list)
    allowed_ops: list[EditOp] = Field(default_factory=list)


class ToolContract(StrictModel):
    """Metadata specification of a registered read or write tool."""

    tool: str = Field(min_length=1)
    kind: ActionKind
    owner: str = Field(min_length=1)
    args_model_name: str | None = None
    preconditions: list[ConditionRef] = Field(default_factory=list)
    postconditions: list[ConditionRef] = Field(default_factory=list)
    allowed_tables: list[str] = Field(default_factory=list)
    allowed_fields: dict[str, list[str]] = Field(default_factory=dict)
    requires_evidence: bool = False
    idempotent: bool = True
    description: str = ""
    display: ToolDisplayMeta | None = None
    repair: ToolRepairMeta | None = None


# Frozen tool catalogue specification (BE3 owns executable write handlers in tools/).
TOOL_CATALOGUE: dict[str, ToolContract] = {
    ReadToolName.INSPECT_SCHEMA.value: ToolContract(
        tool=ReadToolName.INSPECT_SCHEMA.value,
        kind=ActionKind.READ,
        owner="BE1/BE4",
        allowed_tables=["imports", "mapping_versions"],
        description="Inspect scoped source schema and confirmed mapping.",
    ),
    ReadToolName.SEARCH_ORDERS.value: ToolContract(
        tool=ReadToolName.SEARCH_ORDERS.value,
        kind=ActionKind.READ,
        owner="BE1/BE4",
        allowed_tables=["orders"],
        description="Search orders within authenticated tenant/branch/date scope.",
    ),
    ReadToolName.SEARCH_PAYMENTS.value: ToolContract(
        tool=ReadToolName.SEARCH_PAYMENTS.value,
        kind=ActionKind.READ,
        owner="BE1/BE4",
        allowed_tables=["payments", "payment_allocations"],
        description="Search canonical payments within authorized scope.",
    ),
    ReadToolName.RECONCILE_RECORDS.value: ToolContract(
        tool=ReadToolName.RECONCILE_RECORDS.value,
        kind=ActionKind.READ,
        owner="BE1/BE4",
        allowed_tables=["orders", "payments", "settlement_records", "payment_allocations"],
        description="Run deterministic scoped reconciliation and return discrepancy IDs.",
    ),
    ReadToolName.GET_RECORD_EVIDENCE.value: ToolContract(
        tool=ReadToolName.GET_RECORD_EVIDENCE.value,
        kind=ActionKind.READ,
        owner="BE1/BE4",
        allowed_tables=["evidence", "evidence_edges", "source_records"],
        description="Resolve opaque scoped evidence handles and source locators.",
    ),
    ReadToolName.GET_BUSINESS_RULES.value: ToolContract(
        tool=ReadToolName.GET_BUSINESS_RULES.value,
        kind=ActionKind.READ,
        owner="BE2/BE4",
        allowed_tables=[],
        description="Read admin-approved versioned business rules.",
    ),
    ReadToolName.GENERATE_RECONCILIATION_REPORT.value: ToolContract(
        tool=ReadToolName.GENERATE_RECONCILIATION_REPORT.value,
        kind=ActionKind.READ,
        owner="BE1/BE4",
        allowed_tables=["orders", "payments", "payment_allocations", "review_cases"],
        description="Generate deterministic reconciliation report from verified state.",
    ),
    WriteToolName.ALLOCATE_PAYMENT.value: ToolContract(
        tool=WriteToolName.ALLOCATE_PAYMENT.value,
        kind=ActionKind.WRITE,
        owner="BE3",
        args_model_name="AllocatePaymentArgs",
        preconditions=[
            ConditionRef(
                condition_id="payment_exists_confirmed",
                timing=InvariantTiming.ALWAYS,
                description="Payment exists, is confirmed, and is not reversed.",
            ),
            ConditionRef(
                condition_id="order_exists_in_scope",
                timing=InvariantTiming.ALWAYS,
                description="Order exists within authorized tenant and branch scope.",
            ),
            ConditionRef(
                condition_id="eligible_evidence_within_bound",
                timing=InvariantTiming.ALWAYS,
                description="Eligible evidence backs (payment_id, order_id) within amount cap.",
            ),
        ],
        postconditions=[
            ConditionRef(
                condition_id="payment_total_allocated_lte_effective",
                timing=InvariantTiming.ALWAYS,
                description="Sum of active allocations per payment <= effective payment amount.",
            ),
            ConditionRef(
                condition_id="order_total_allocated_lte_payable",
                timing=InvariantTiming.ALWAYS,
                description="Sum of active allocations per order <= order amount_vnd.",
            ),
        ],
        allowed_tables=["payment_allocations"],
        allowed_fields={
            "payment_allocations": [
                "payment_id",
                "order_id",
                "amount_vnd",
                "evidence_id",
                "idempotency_key",
                "status",
            ]
        },
        requires_evidence=True,
        description="Allocate verified confirmed payment amount (integer VND) to an order.",
        display=ToolDisplayMeta(
            step_title="Phân bổ thanh toán",
            change_template="Thêm phân bổ {amount_vnd} ₫",
        ),
        repair=ToolRepairMeta(
            adjustable_args=["amount_vnd", "payment_id"],
            replaceable_with=[WriteToolName.CREATE_REVIEW_CASE.value],
            allowed_ops=[
                EditOp.ADJUST,
                EditOp.REPLACE,
                EditOp.REMOVE,
                EditOp.DEFER,
                EditOp.SPLIT,
            ],
        ),
    ),
    WriteToolName.UPDATE_PAYMENT_STATUS.value: ToolContract(
        tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
        kind=ActionKind.WRITE,
        owner="BE3",
        args_model_name="UpdatePaymentStatusArgs",
        preconditions=[
            ConditionRef(
                condition_id="order_exists_in_scope",
                timing=InvariantTiming.ALWAYS,
                description="Order exists in authorized tenant/branch scope.",
            ),
            ConditionRef(
                condition_id="valid_status_transition",
                timing=InvariantTiming.ALWAYS,
                description="Requested payment_status transition is valid for current balance.",
            ),
        ],
        postconditions=[
            ConditionRef(
                condition_id="paid_requires_full_allocation",
                timing=InvariantTiming.AT_END,
                description="Order marked Paid has verified allocations == payable and no blocker.",
            ),
        ],
        allowed_tables=["orders"],
        allowed_fields={"orders": ["payment_status", "row_version", "updated_at"]},
        requires_evidence=True,
        description="Update reconciliation payment_status projection on an order.",
        display=ToolDisplayMeta(
            step_title="Cập nhật trạng thái đơn",
            change_template="Chờ → {status}",
        ),
        repair=ToolRepairMeta(
            adjustable_args=["status"],
            replaceable_with=[WriteToolName.CREATE_REVIEW_CASE.value],
            allowed_ops=[EditOp.REPLACE, EditOp.REMOVE, EditOp.DEFER, EditOp.SPLIT],
        ),
    ),
    WriteToolName.LINK_SOURCE_RECORD.value: ToolContract(
        tool=WriteToolName.LINK_SOURCE_RECORD.value,
        kind=ActionKind.WRITE,
        owner="BE3",
        args_model_name="LinkSourceRecordArgs",
        preconditions=[
            ConditionRef(
                condition_id="same_provider_identity_verified",
                timing=InvariantTiming.ALWAYS,
                description="Source record shares verified provider transaction identity.",
            ),
        ],
        postconditions=[
            ConditionRef(
                condition_id="raw_sources_unchanged",
                timing=InvariantTiming.ALWAYS,
                description="Raw source records remain strictly immutable.",
            ),
        ],
        allowed_tables=["payment_source_links"],
        allowed_fields={
            "payment_source_links": ["payment_id", "source_record_id", "verified_by_rule"]
        },
        requires_evidence=True,
        description="Link duplicate raw source representation to canonical payment (no delete).",
    ),
    WriteToolName.CREATE_REVIEW_CASE.value: ToolContract(
        tool=WriteToolName.CREATE_REVIEW_CASE.value,
        kind=ActionKind.WRITE,
        owner="BE3",
        args_model_name="CreateReviewCaseArgs",
        preconditions=[
            ConditionRef(
                condition_id="target_exists_in_scope",
                timing=InvariantTiming.ALWAYS,
                description="Target order or payment exists in authorized branch scope.",
            ),
        ],
        postconditions=[
            ConditionRef(
                condition_id="review_case_not_marked_paid",
                timing=InvariantTiming.ALWAYS,
                description="Creating a review case never implies Paid status.",
            ),
        ],
        allowed_tables=[],
        allowed_fields={},
        requires_evidence=False,
        description="Escalate ambiguous or unresolved discrepancy for manual human review.",
        display=ToolDisplayMeta(
            step_title="Chuyển người kiểm tra",
            change_template="Không đổi dữ liệu",
        ),
        repair=ToolRepairMeta(
            allowed_ops=[EditOp.REMOVE],
        ),
    ),
    WriteToolName.MARK_DUPLICATE.value: ToolContract(
        tool=WriteToolName.MARK_DUPLICATE.value,
        kind=ActionKind.WRITE,
        owner="BE3",
        args_model_name="MarkDuplicateArgs",
        preconditions=[
            ConditionRef(
                condition_id="payment_exists_confirmed",
                timing=InvariantTiming.ALWAYS,
                description="Suspected duplicate payment exists within authorized branch scope.",
            ),
            ConditionRef(
                condition_id="duplicate_target_exists_in_scope",
                timing=InvariantTiming.ALWAYS,
                description="Canonical original payment exists in authorized branch scope.",
            ),
        ],
        postconditions=[
            ConditionRef(
                condition_id="raw_sources_unchanged",
                timing=InvariantTiming.ALWAYS,
                description="Original payment and raw sources remain strictly immutable.",
            ),
        ],
        allowed_tables=["payment_duplicate_flags"],
        allowed_fields={
            "payment_duplicate_flags": [
                "flag_id",
                "payment_id",
                "duplicate_of_payment_id",
                "evidence_id",
                "status",
                "idempotency_key",
            ]
        },
        requires_evidence=True,
        description=(
            "Flag a suspected duplicate payment without mutating the canonical payments row."
        ),
        display=ToolDisplayMeta(
            step_title="Đánh dấu giao dịch trùng",
            change_template="Hợp lệ → Nghi trùng",
        ),
        repair=ToolRepairMeta(allowed_ops=[EditOp.REMOVE]),
    ),
    WriteToolName.FIX_BRANCH.value: ToolContract(
        tool=WriteToolName.FIX_BRANCH.value,
        kind=ActionKind.WRITE,
        owner="BE3",
        args_model_name="FixBranchArgs",
        preconditions=[
            ConditionRef(
                condition_id="order_branch_empty_for_fix",
                timing=InvariantTiming.ALWAYS,
                description="Order exists in tenant and currently has an empty/unassigned branch.",
            ),
            ConditionRef(
                condition_id="settlement_evidence_confirms_branch",
                timing=InvariantTiming.ALWAYS,
                description="Verified settlement evidence confirms the target branch_id.",
            ),
        ],
        postconditions=[
            ConditionRef(
                condition_id="raw_sources_unchanged",
                timing=InvariantTiming.ALWAYS,
                description="Raw source records remain strictly immutable.",
            ),
        ],
        allowed_tables=["orders"],
        allowed_fields={"orders": ["branch_id", "row_version", "updated_at"]},
        requires_evidence=True,
        description="Populate missing order branch_id from verified settlement evidence.",
        display=ToolDisplayMeta(
            step_title="Sửa mã chi nhánh",
            change_template="Để trống → Chi nhánh {branch_id}",
        ),
        repair=ToolRepairMeta(allowed_ops=[EditOp.REMOVE, EditOp.DEFER]),
    ),
}
