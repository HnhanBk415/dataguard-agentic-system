"""Scoped MCP read client used by the LangGraph planner with full read-call tracing."""

from __future__ import annotations

from typing import Any

from pydantic import Field, StrictInt

from dataguard.core.base import StrictModel
from dataguard.core.plan import ReadToolName
from dataguard.mcp.read_tools import MCPToolResult, ScopedReadContext, ScopedReadGateway


class ReadCallRecord(StrictModel):
    """Audit-safe summary of one scoped read tool call made during planning."""

    read_ref: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    ok: bool
    row_count: StrictInt = Field(default=0, ge=0)
    truncated: bool = False
    violation_codes: list[str] = Field(default_factory=list)


class ScopedMCPClient:
    """Planner-facing client enforcing trusted server context on every MCP read tool."""

    def __init__(self, gateway: ScopedReadGateway, ctx: ScopedReadContext) -> None:
        self._gateway = gateway
        self._ctx = ctx
        self._history: list[ReadCallRecord] = []

    @property
    def history(self) -> list[ReadCallRecord]:
        return list(self._history)

    def available_tools(self) -> list[str]:
        return self._gateway.list_tool_names()

    def call(
        self,
        tool_name: str | ReadToolName,
        args: dict[str, Any] | None = None,
    ) -> MCPToolResult:
        name = tool_name.value if isinstance(tool_name, ReadToolName) else tool_name
        result = self._gateway.call_read_tool(self._ctx, name, args)
        self._history.append(
            ReadCallRecord(
                read_ref=result.read_ref,
                tool=result.tool,
                ok=result.ok,
                row_count=result.row_count,
                truncated=result.truncated,
                violation_codes=[v.code.value for v in result.violations],
            )
        )
        return result

    def inspect_schema(self, import_id: str | None = None) -> MCPToolResult:
        return self.call(ReadToolName.INSPECT_SCHEMA, {"import_id": import_id} if import_id else {})

    def search_orders(self, *, limit: int = 50, offset: int = 0) -> MCPToolResult:
        return self.call(ReadToolName.SEARCH_ORDERS, {"limit": limit, "offset": offset})

    def search_payments(self, *, limit: int = 50, offset: int = 0) -> MCPToolResult:
        return self.call(ReadToolName.SEARCH_PAYMENTS, {"limit": limit, "offset": offset})

    def reconcile_records(self) -> MCPToolResult:
        return self.call(ReadToolName.RECONCILE_RECORDS, {})

    def get_record_evidence(self, evidence_ids: list[str] | None = None) -> MCPToolResult:
        return self.call(
            ReadToolName.GET_RECORD_EVIDENCE,
            {"evidence_ids": evidence_ids} if evidence_ids else {},
        )

    def get_business_rules(self) -> MCPToolResult:
        return self.call(ReadToolName.GET_BUSINESS_RULES, {})

    def generate_reconciliation_report(self) -> MCPToolResult:
        return self.call(ReadToolName.GENERATE_RECONCILIATION_REPORT, {})
