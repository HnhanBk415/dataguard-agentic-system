"""Typed domain write handlers shared by sandbox simulation and runtime commit (BE3).

CRITICAL TRANSACTION OWNERSHIP RULE:
Handlers execute SQL statements on the caller-provided SQLite connection and NEVER
open, commit, or roll back transactions. During simulation, `Simulator.run()` owns
the isolated in-memory clone; during commit, BE2 owns `BEGIN IMMEDIATE`.

CRITICAL DETERMINISM RULE:
Handlers NEVER call `uuid4()` or wall-clock `datetime.now()`. All generated IDs,
idempotency keys, and timestamps derive deterministically from `(plan_id, action_id,
tool, args, simulated_at)` so replaying on the same snapshot yields byte-identical diffs.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from dataguard.core.base import sha256_canonical
from dataguard.core.plan import (
    Action,
    AllocatePaymentArgs,
    CreateReviewCaseArgs,
    FixBranchArgs,
    LinkSourceRecordArgs,
    MarkDuplicateArgs,
    UpdatePaymentStatusArgs,
    WriteToolName,
)
from dataguard.core.policy_model import Principal, TaskScope


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    """Trusted server-side context passed to every typed write handler."""

    plan_id: str
    revision: int
    principal: Principal
    scope: TaskScope
    simulated_at: datetime

    @property
    def tenant_id(self) -> str:
        return self.scope.tenant_id

    @property
    def timestamp_iso(self) -> str:
        return self.simulated_at.isoformat()


@dataclass(frozen=True, slots=True)
class HandlerResult:
    """Structured summary returned by a typed write handler after executing SQL."""

    action_id: str
    tool: str
    affected_pks: dict[str, list[str]]
    metadata: dict[str, Any]


WriteHandlerFn = Callable[[sqlite3.Connection, Action, ExecutionContext], HandlerResult]


def deterministic_id(prefix: str, *parts: Any, length: int = 12) -> str:
    """Generate a deterministic identifier from canonical inputs (no random UUIDs)."""
    digest = sha256_canonical(list(parts))[:length].upper()
    return f"{prefix}-{digest}"


def handle_allocate_payment(
    conn: sqlite3.Connection,
    action: Action,
    ctx: ExecutionContext,
) -> HandlerResult:
    """Insert an active verified payment allocation row (integer VND)."""
    args = AllocatePaymentArgs.model_validate(action.args)
    if not action.evidence_ids:
        raise ValueError("allocate_payment requires at least one eligible evidence_id")
    evidence_id = action.evidence_ids[0]

    allocation_id = deterministic_id(
        "ALLOC",
        ctx.tenant_id,
        ctx.plan_id,
        action.action_id,
        args.payment_id,
        args.order_id,
        args.amount_vnd,
        evidence_id,
    )
    idempotency_key = deterministic_id(
        "IDEM-ALLOC",
        ctx.tenant_id,
        ctx.plan_id,
        action.action_id,
        args.payment_id,
        args.order_id,
        args.amount_vnd,
        evidence_id,
        length=16,
    )

    conn.execute(
        """
        INSERT INTO payment_allocations (
            allocation_id, tenant_id, payment_id, order_id,
            amount_vnd, evidence_id, idempotency_key, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Active', ?)
        """,
        (
            allocation_id,
            ctx.tenant_id,
            args.payment_id,
            args.order_id,
            args.amount_vnd,
            evidence_id,
            idempotency_key,
            ctx.timestamp_iso,
        ),
    )
    return HandlerResult(
        action_id=action.action_id,
        tool=WriteToolName.ALLOCATE_PAYMENT.value,
        affected_pks={"payment_allocations": [allocation_id]},
        metadata={
            "allocation_id": allocation_id,
            "payment_id": args.payment_id,
            "order_id": args.order_id,
            "amount_vnd": args.amount_vnd,
            "evidence_id": evidence_id,
        },
    )


def handle_update_payment_status(
    conn: sqlite3.Connection,
    action: Action,
    ctx: ExecutionContext,
) -> HandlerResult:
    """Update reconciliation payment_status projection on an order (increments row_version)."""
    args = UpdatePaymentStatusArgs.model_validate(action.args)
    cursor = conn.execute(
        """
        UPDATE orders
        SET payment_status = ?,
            row_version = row_version + 1,
            updated_at = ?
        WHERE order_id = ? AND tenant_id = ?
        """,
        (
            args.status.value,
            ctx.timestamp_iso,
            args.order_id,
            ctx.tenant_id,
        ),
    )
    if cursor.rowcount != 1:
        raise ValueError(
            f"update_payment_status expected 1 order row for {args.order_id!r}, "
            f"modified {cursor.rowcount}"
        )
    return HandlerResult(
        action_id=action.action_id,
        tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
        affected_pks={"orders": [args.order_id]},
        metadata={"order_id": args.order_id, "payment_status": args.status.value},
    )


def handle_link_source_record(
    conn: sqlite3.Connection,
    action: Action,
    ctx: ExecutionContext,
) -> HandlerResult:
    """Link a verified duplicate raw source_record to a canonical payment (raw stays immutable)."""
    args = LinkSourceRecordArgs.model_validate(action.args)
    link_id = deterministic_id(
        "PSL",
        ctx.tenant_id,
        args.payment_id,
        args.source_record_id,
    )
    conn.execute(
        """
        INSERT INTO payment_source_links (
            link_id, tenant_id, payment_id, source_record_id,
            verified_by_rule, created_at
        ) VALUES (?, ?, ?, ?, 'R08_PROVIDER_TXN_IDENTITY', ?)
        """,
        (
            link_id,
            ctx.tenant_id,
            args.payment_id,
            args.source_record_id,
            ctx.timestamp_iso,
        ),
    )
    return HandlerResult(
        action_id=action.action_id,
        tool=WriteToolName.LINK_SOURCE_RECORD.value,
        affected_pks={"payment_source_links": [link_id]},
        metadata={
            "link_id": link_id,
            "payment_id": args.payment_id,
            "source_record_id": args.source_record_id,
        },
    )


def _resolve_review_branch(
    conn: sqlite3.Connection,
    tenant_id: str,
    order_id: str | None,
    payment_id: str | None,
) -> str:
    if order_id:
        row = conn.execute(
            "SELECT branch_id FROM orders WHERE order_id = ? AND tenant_id = ?",
            (order_id, tenant_id),
        ).fetchone()
        if row is not None:
            return str(row["branch_id"])
    if payment_id:
        row = conn.execute(
            "SELECT branch_scope FROM payments WHERE payment_id = ? AND tenant_id = ?",
            (payment_id, tenant_id),
        ).fetchone()
        if row is not None:
            return str(row["branch_scope"])
    raise ValueError("Unable to resolve branch_id for review case target.")


def handle_create_review_case(
    conn: sqlite3.Connection,
    action: Action,
    ctx: ExecutionContext,
) -> HandlerResult:
    """Escalate an unresolved discrepancy for manual review (WAITING_HUMAN, no DB diff)."""
    args = CreateReviewCaseArgs.model_validate(action.args)
    branch_id = _resolve_review_branch(conn, ctx.tenant_id, args.order_id, args.payment_id)

    case_id = deterministic_id(
        "CASE",
        ctx.tenant_id,
        ctx.plan_id,
        action.action_id,
        args.order_id,
        args.payment_id,
        args.reason_code,
    )
    return HandlerResult(
        action_id=action.action_id,
        tool=WriteToolName.CREATE_REVIEW_CASE.value,
        affected_pks={},
        metadata={
            "case_id": case_id,
            "branch_id": branch_id,
            "order_id": args.order_id,
            "payment_id": args.payment_id,
            "reason_code": args.reason_code,
            "waiting_human": True,
        },
    )


def handle_mark_duplicate(
    conn: sqlite3.Connection,
    action: Action,
    ctx: ExecutionContext,
) -> HandlerResult:
    """Flag a suspected duplicate payment without modifying canonical payments rows."""
    args = MarkDuplicateArgs.model_validate(action.args)
    if not action.evidence_ids:
        raise ValueError("mark_duplicate requires at least one verified evidence_id")
    evidence_id = action.evidence_ids[0]
    flag_id = deterministic_id(
        "DUP",
        ctx.tenant_id,
        ctx.plan_id,
        action.action_id,
        args.payment_id,
        args.duplicate_of,
    )
    idempotency_key = deterministic_id(
        "IDEM-DUP",
        ctx.tenant_id,
        ctx.plan_id,
        action.action_id,
        args.payment_id,
        args.duplicate_of,
        length=16,
    )
    conn.execute(
        """
        INSERT INTO payment_duplicate_flags (
            flag_id, tenant_id, payment_id, duplicate_of_payment_id,
            evidence_id, status, idempotency_key, created_at
        ) VALUES (?, ?, ?, ?, ?, 'SuspectedDuplicate', ?, ?)
        """,
        (
            flag_id,
            ctx.tenant_id,
            args.payment_id,
            args.duplicate_of,
            evidence_id,
            idempotency_key,
            ctx.timestamp_iso,
        ),
    )
    return HandlerResult(
        action_id=action.action_id,
        tool=WriteToolName.MARK_DUPLICATE.value,
        affected_pks={"payment_duplicate_flags": [flag_id]},
        metadata={
            "flag_id": flag_id,
            "payment_id": args.payment_id,
            "duplicate_of": args.duplicate_of,
            "evidence_id": evidence_id,
        },
    )


def handle_fix_branch(
    conn: sqlite3.Connection,
    action: Action,
    ctx: ExecutionContext,
) -> HandlerResult:
    """Populate an empty/unassigned order branch_id from verified settlement evidence."""
    args = FixBranchArgs.model_validate(action.args)
    cursor = conn.execute(
        """
        UPDATE orders
        SET branch_id = ?,
            row_version = row_version + 1,
            updated_at = ?
        WHERE order_id = ? AND tenant_id = ? AND (branch_id = '' OR branch_id = 'UNASSIGNED')
        """,
        (
            args.branch_id,
            ctx.timestamp_iso,
            args.order_id,
            ctx.tenant_id,
        ),
    )
    if cursor.rowcount != 1:
        raise ValueError(
            f"fix_branch expected 1 unassigned order row for {args.order_id!r}, "
            f"modified {cursor.rowcount}"
        )
    return HandlerResult(
        action_id=action.action_id,
        tool=WriteToolName.FIX_BRANCH.value,
        affected_pks={"orders": [args.order_id]},
        metadata={"order_id": args.order_id, "branch_id": args.branch_id},
    )


DEFAULT_WRITE_HANDLERS: dict[str, WriteHandlerFn] = {
    WriteToolName.ALLOCATE_PAYMENT.value: handle_allocate_payment,
    WriteToolName.UPDATE_PAYMENT_STATUS.value: handle_update_payment_status,
    WriteToolName.LINK_SOURCE_RECORD.value: handle_link_source_record,
    WriteToolName.CREATE_REVIEW_CASE.value: handle_create_review_case,
    WriteToolName.MARK_DUPLICATE.value: handle_mark_duplicate,
    WriteToolName.FIX_BRANCH.value: handle_fix_branch,
}

__all__ = [
    "DEFAULT_WRITE_HANDLERS",
    "ExecutionContext",
    "HandlerResult",
    "WriteHandlerFn",
    "deterministic_id",
    "handle_allocate_payment",
    "handle_create_review_case",
    "handle_fix_branch",
    "handle_link_source_record",
    "handle_mark_duplicate",
    "handle_update_payment_status",
]
