"""Backend-owned ToolRegistry binding frozen ToolContracts to typed write handlers (BE3)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from dataguard.core.contracts import TOOL_CATALOGUE, ResourceFootprint, ToolContract
from dataguard.core.plan import (
    WRITE_ARGS_MODELS,
    Action,
    ActionKind,
    WriteToolName,
)
from dataguard.tools.handlers import (
    DEFAULT_WRITE_HANDLERS,
    ExecutionContext,
    HandlerResult,
    WriteHandlerFn,
)


@dataclass(frozen=True, slots=True)
class RegisteredWriteTool:
    """Pairing of a frozen ToolContract with its executable private handler."""

    contract: ToolContract
    handler: WriteHandlerFn


class ToolRegistry:
    """Backend-owned registry of executable typed write tools and footprint extractors.

    LLM output can only select a tool by name and provide strict typed arguments;
    all SQL logic, allowed tables/fields, and condition IDs live here.
    """

    def __init__(
        self,
        *,
        catalogue: dict[str, ToolContract] | None = None,
        handlers: dict[str, WriteHandlerFn] | None = None,
    ) -> None:
        self._catalogue: dict[str, ToolContract] = dict(catalogue or TOOL_CATALOGUE)
        raw_handlers = dict(handlers or DEFAULT_WRITE_HANDLERS)
        self._write_tools: dict[str, RegisteredWriteTool] = {}

        for tool_name, handler in raw_handlers.items():
            contract = self._catalogue.get(tool_name)
            if contract is None:
                raise ValueError(f"Handler registered for unknown tool contract: {tool_name}")
            if contract.kind != ActionKind.WRITE:
                raise ValueError(f"Write handler cannot bind to non-write tool: {tool_name}")
            self._write_tools[tool_name] = RegisteredWriteTool(
                contract=contract,
                handler=handler,
            )

    def get_contract(self, tool_name: str) -> ToolContract:
        contract = self._catalogue.get(tool_name)
        if contract is None:
            raise KeyError(f"Unknown tool contract: {tool_name}")
        return contract

    def get_write_tool(self, tool_name: str) -> RegisteredWriteTool:
        entry = self._write_tools.get(tool_name)
        if entry is None:
            raise KeyError(f"No write handler registered for tool: {tool_name}")
        return entry

    def list_write_tools(self) -> list[str]:
        return sorted(self._write_tools.keys())

    def validate_action_args(self, action: Action) -> dict[str, object]:
        """Re-validate write action arguments against the frozen strict Pydantic model."""
        if action.kind != ActionKind.WRITE:
            raise ValueError(f"Action {action.action_id} is not a write action")
        write_tool = WriteToolName(action.tool)
        model_cls = WRITE_ARGS_MODELS[write_tool]
        validated = model_cls.model_validate(action.args)
        return validated.model_dump(mode="python")

    def compute_footprint(self, action: Action) -> ResourceFootprint:
        """Compute static + argument-derived ResourceFootprint for a write action."""
        entry = self.get_write_tool(action.tool)
        contract = entry.contract
        args = action.args

        tables_read: set[str] = set()
        payment_ids: list[str] = []
        order_ids: list[str] = []
        record_keys: list[str] = []

        if action.tool == WriteToolName.ALLOCATE_PAYMENT.value:
            tables_read.update({"payments", "orders", "evidence", "payment_allocations"})
            payment_id = str(args["payment_id"])
            order_id = str(args["order_id"])
            payment_ids.append(payment_id)
            order_ids.append(order_id)
            record_keys.extend([f"payment:{payment_id}", f"order:{order_id}"])
        elif action.tool == WriteToolName.UPDATE_PAYMENT_STATUS.value:
            tables_read.update({"orders", "payment_allocations", "review_cases", "evidence"})
            order_id = str(args["order_id"])
            order_ids.append(order_id)
            record_keys.append(f"order:{order_id}")
        elif action.tool == WriteToolName.LINK_SOURCE_RECORD.value:
            tables_read.update({"payments", "source_records", "payment_source_links", "evidence"})
            payment_id = str(args["payment_id"])
            source_record_id = str(args["source_record_id"])
            payment_ids.append(payment_id)
            record_keys.extend([f"payment:{payment_id}", f"source_record:{source_record_id}"])
        elif action.tool == WriteToolName.CREATE_REVIEW_CASE.value:
            tables_read.update({"orders", "payments", "review_cases", "evidence"})
            if args.get("order_id"):
                oid = str(args["order_id"])
                order_ids.append(oid)
                record_keys.append(f"order:{oid}")
            if args.get("payment_id"):
                pid = str(args["payment_id"])
                payment_ids.append(pid)
                record_keys.append(f"payment:{pid}")
        elif action.tool == WriteToolName.MARK_DUPLICATE.value:
            tables_read.update({"payments", "payment_duplicate_flags", "evidence"})
            pid = str(args["payment_id"])
            dup_of = str(args["duplicate_of"])
            payment_ids.extend([pid, dup_of])
            record_keys.extend([f"payment:{pid}", f"payment:{dup_of}"])
        elif action.tool == WriteToolName.FIX_BRANCH.value:
            tables_read.update({"orders", "settlement_records", "evidence"})
            oid = str(args["order_id"])
            order_ids.append(oid)
            record_keys.append(f"order:{oid}")

        return ResourceFootprint(
            tables_read=sorted(tables_read),
            tables_written=sorted(contract.allowed_tables),
            fields_written={
                tbl: sorted(fields) for tbl, fields in sorted(contract.allowed_fields.items())
            },
            payment_ids=sorted(set(payment_ids)),
            order_ids=sorted(set(order_ids)),
            record_keys=sorted(set(record_keys)),
            induced_tables=[],
        )

    def execute_action(
        self,
        conn: sqlite3.Connection,
        action: Action,
        ctx: ExecutionContext,
    ) -> HandlerResult:
        """Validate args and execute the registered typed write handler (no commit/rollback)."""
        self.validate_action_args(action)
        entry = self.get_write_tool(action.tool)
        return entry.handler(conn, action, ctx)


def get_default_tool_registry() -> ToolRegistry:
    """Return a ToolRegistry bound to all four frozen write tools."""
    return ToolRegistry()


__all__ = [
    "RegisteredWriteTool",
    "ToolRegistry",
    "get_default_tool_registry",
]
