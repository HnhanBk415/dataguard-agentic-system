"""Typed tool registry and domain write handlers shared by simulation and commit (BE3)."""

from .handlers import (
    DEFAULT_WRITE_HANDLERS,
    ExecutionContext,
    HandlerResult,
    WriteHandlerFn,
    deterministic_id,
    handle_allocate_payment,
    handle_create_review_case,
    handle_link_source_record,
    handle_update_payment_status,
)
from .registry import RegisteredWriteTool, ToolRegistry, get_default_tool_registry

__all__ = [
    "DEFAULT_WRITE_HANDLERS",
    "ExecutionContext",
    "HandlerResult",
    "RegisteredWriteTool",
    "ToolRegistry",
    "WriteHandlerFn",
    "deterministic_id",
    "get_default_tool_registry",
    "handle_allocate_payment",
    "handle_create_review_case",
    "handle_link_source_record",
    "handle_update_payment_status",
]
