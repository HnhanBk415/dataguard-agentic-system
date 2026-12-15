"""Read-only MCP server exposing the 7 scoped DataGuard read tools (zero write tools)."""

from __future__ import annotations

from typing import Any

from dataguard.core.plan import ReadToolName
from dataguard.mcp.read_tools import (
    MANDATORY_MCP_READ_TOOLS,
    ScopedReadContext,
    ScopedReadGateway,
)


def _instantiate_mcp_server(name: str) -> Any:
    """Create MCP server compatible with mcp >= 2.0 (MCPServer) and mcp 1.x (FastMCP)."""
    try:
        from mcp.server import MCPServer

        return MCPServer(
            name=name,
            instructions=(
                "DataGuard read-only MCP gateway. Server enforces tenant/branch/date scope "
                "and policy before every read. No write tools are exposed via MCP."
            ),
        )
    except ImportError:
        from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]

        return FastMCP(name)


def create_mcp_read_server(
    gateway: ScopedReadGateway,
    ctx: ScopedReadContext,
    *,
    server_name: str = "dataguard-read-gateway",
) -> Any:
    """Build an MCP server bound to a trusted server-side ScopedReadContext.

    Exposes ONLY the 7 read tools defined in core.ReadToolName.
    Write proposals remain structured planner outputs executed through private BE3 handlers.
    """
    server = _instantiate_mcp_server(server_name)

    @server.tool(
        name=ReadToolName.INSPECT_SCHEMA.value,
        description="Inspect confirmed schema and column mappings for scoped task imports.",
    )
    def inspect_schema(import_id: str | None = None) -> dict[str, Any]:
        return gateway.call_read_tool(
            ctx,
            ReadToolName.INSPECT_SCHEMA.value,
            {"import_id": import_id} if import_id else {},
        ).model_dump(mode="json")

    @server.tool(
        name=ReadToolName.SEARCH_ORDERS.value,
        description="Search orders within server-enforced tenant, branch, and date scope.",
    )
    def search_orders(limit: int = 50, offset: int = 0) -> dict[str, Any]:
        return gateway.call_read_tool(
            ctx,
            ReadToolName.SEARCH_ORDERS.value,
            {"limit": limit, "offset": offset},
        ).model_dump(mode="json")

    @server.tool(
        name=ReadToolName.SEARCH_PAYMENTS.value,
        description="Search canonical payments within server-enforced scope.",
    )
    def search_payments(limit: int = 50, offset: int = 0) -> dict[str, Any]:
        return gateway.call_read_tool(
            ctx,
            ReadToolName.SEARCH_PAYMENTS.value,
            {"limit": limit, "offset": offset},
        ).model_dump(mode="json")

    @server.tool(
        name=ReadToolName.RECONCILE_RECORDS.value,
        description="Run deterministic scoped reconciliation and return cases and eligible links.",
    )
    def reconcile_records() -> dict[str, Any]:
        return gateway.call_read_tool(
            ctx,
            ReadToolName.RECONCILE_RECORDS.value,
            {},
        ).model_dump(mode="json")

    @server.tool(
        name=ReadToolName.GET_RECORD_EVIDENCE.value,
        description="Resolve opaque scoped evidence handles and source locators.",
    )
    def get_record_evidence(evidence_ids: list[str] | None = None) -> dict[str, Any]:
        return gateway.call_read_tool(
            ctx,
            ReadToolName.GET_RECORD_EVIDENCE.value,
            {"evidence_ids": evidence_ids} if evidence_ids else {},
        ).model_dump(mode="json")

    @server.tool(
        name=ReadToolName.GET_BUSINESS_RULES.value,
        description="Read admin-approved versioned business rules (read-only).",
    )
    def get_business_rules() -> dict[str, Any]:
        return gateway.call_read_tool(
            ctx,
            ReadToolName.GET_BUSINESS_RULES.value,
            {},
        ).model_dump(mode="json")

    @server.tool(
        name=ReadToolName.GENERATE_RECONCILIATION_REPORT.value,
        description="Generate deterministic reconciliation report from validated state.",
    )
    def generate_reconciliation_report() -> dict[str, Any]:
        return gateway.call_read_tool(
            ctx,
            ReadToolName.GENERATE_RECONCILIATION_REPORT.value,
            {},
        ).model_dump(mode="json")

    _ = (
        inspect_schema,
        search_orders,
        search_payments,
        reconcile_records,
        get_record_evidence,
        get_business_rules,
        generate_reconciliation_report,
    )
    return server


__all__ = ["MANDATORY_MCP_READ_TOOLS", "create_mcp_read_server"]
