"""Policy-scoped MCP read gateway enforcing server-side authority before every read."""

from __future__ import annotations

import sqlite3
from typing import Any, Protocol

from pydantic import Field, StrictInt

from dataguard.core.base import StrictModel
from dataguard.core.contracts import TOOL_CATALOGUE
from dataguard.core.evidence import EligibleLink, Evidence
from dataguard.core.interfaces import PolicyService
from dataguard.core.plan import ReadToolName
from dataguard.core.policy_model import EffectivePolicy, Principal, TaskScope
from dataguard.core.violation import Violation, ViolationCode, ViolationStage

MAX_READ_LIMIT = 100
DEFAULT_MAX_READ_CALLS = 20
MAX_NOTE_PREVIEW_CHARS = 160

MANDATORY_MCP_READ_TOOLS: tuple[ReadToolName, ...] = (
    ReadToolName.INSPECT_SCHEMA,
    ReadToolName.SEARCH_ORDERS,
    ReadToolName.SEARCH_PAYMENTS,
    ReadToolName.RECONCILE_RECORDS,
    ReadToolName.GET_RECORD_EVIDENCE,
    ReadToolName.GET_BUSINESS_RULES,
    ReadToolName.GENERATE_RECONCILIATION_REPORT,
)


class ReadBackend(Protocol):
    """Read-only domain & rules adapter consumed behind ScopedReadGateway (BE1/BE2 own impls)."""

    def inspect_schema(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
        *,
        import_id: str | None = None,
    ) -> dict[str, Any]: ...

    def search_orders(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]: ...

    def search_payments(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]: ...

    def reconcile_records(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
    ) -> dict[str, Any]: ...

    def get_record_evidence(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
        *,
        evidence_ids: list[str] | None = None,
    ) -> list[Evidence]: ...

    def list_eligible_links(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
    ) -> list[EligibleLink]: ...

    def get_business_rules(
        self,
        principal: Principal,
        scope: TaskScope,
    ) -> list[dict[str, Any]]: ...

    def generate_reconciliation_report(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
    ) -> dict[str, Any]: ...


class ScopedReadContext:
    """Trusted server-side context bound to a run (never sourced from LLM arguments)."""

    def __init__(
        self,
        *,
        principal: Principal,
        scope: TaskScope,
        policy: EffectivePolicy,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        scope.validate_within_principal(principal)
        self.principal = principal
        self.scope = scope
        self.policy = policy
        self.conn = conn


class MCPToolResult(StrictModel):
    """Structured result returned by every scoped MCP read call."""

    tool: str = Field(min_length=1)
    ok: bool
    data: dict[str, Any] = Field(default_factory=dict)
    violations: list[Violation] = Field(default_factory=list)
    row_count: StrictInt = Field(default=0, ge=0)
    truncated: bool = False
    read_ref: str = Field(min_length=1)


def _sanitize_untrusted_text(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    cleaned = " ".join(value.split())
    if len(cleaned) > MAX_NOTE_PREVIEW_CHARS:
        return f"{cleaned[:MAX_NOTE_PREVIEW_CHARS]}..."
    return cleaned


def _filter_scoped_records(
    records: list[dict[str, Any]],
    scope: TaskScope,
) -> list[dict[str, Any]]:
    """Defense-in-depth scope check ensuring no cross-tenant or cross-branch row reaches LLM."""
    allowed_branches = set(scope.branch_ids)
    safe: list[dict[str, Any]] = []
    for row in records:
        row_tenant = row.get("tenant_id")
        if row_tenant is not None and row_tenant != scope.tenant_id:
            continue
        row_branch = row.get("branch_id") or row.get("branch_scope")
        if row_branch is not None and row_branch not in allowed_branches:
            continue
        sanitized = dict(row)
        for note_key in ("reference_note", "memo", "noi_dung", "note", "notes"):
            if note_key in sanitized:
                sanitized[note_key] = _sanitize_untrusted_text(sanitized[note_key])
        safe.append(sanitized)
    return safe


def _filter_scoped_evidence(evidence_list: list[Evidence], scope: TaskScope) -> list[Evidence]:
    allowed_branches = set(scope.branch_ids)
    result: list[Evidence] = []
    for ev in evidence_list:
        if ev.tenant_id != scope.tenant_id:
            continue
        if not set(ev.branch_scope).issubset(allowed_branches):
            continue
        if ev.capability.revoked:
            continue
        result.append(ev)
    return result


class ScopedReadGateway:
    """Enforces default-deny read policy, pagination bounds, and scope isolation on all 7 tools."""

    def __init__(
        self,
        *,
        backend: ReadBackend,
        policy_service: PolicyService,
        max_read_calls: int = DEFAULT_MAX_READ_CALLS,
    ) -> None:
        self._backend = backend
        self._policy_service = policy_service
        self._max_read_calls = max(1, max_read_calls)
        self._call_counter = 0

    @property
    def call_count(self) -> int:
        return self._call_counter

    def list_tool_names(self) -> list[str]:
        return [t.value for t in MANDATORY_MCP_READ_TOOLS]

    def call_read_tool(
        self,
        ctx: ScopedReadContext,
        tool_name: str,
        args: dict[str, Any] | None = None,
    ) -> MCPToolResult:
        """Authorize and execute a single read-only MCP tool under trusted server scope."""
        self._call_counter += 1
        read_ref = f"READ-{self._call_counter:04d}-{tool_name}"
        raw_args = dict(args or {})

        # 1. Strictly allow only the 7 read tools (never writes, SQL, or unknown tools)
        try:
            tool = ReadToolName(tool_name)
        except ValueError:
            return MCPToolResult(
                tool=tool_name,
                ok=False,
                violations=[
                    Violation(
                        code=ViolationCode.UNAUTHORIZED_TOOL,
                        stage=ViolationStage.POLICY,
                        rule_id="MCP_READ_ONLY_CATALOGUE",
                        repairable=False,
                        sanitized_detail=(
                            f"Tool '{tool_name}' is not in the read-only MCP catalogue."
                        ),
                    )
                ],
                read_ref=read_ref,
            )

        if tool.value not in TOOL_CATALOGUE:
            return MCPToolResult(
                tool=tool.value,
                ok=False,
                violations=[
                    Violation(
                        code=ViolationCode.UNKNOWN_TOOL,
                        stage=ViolationStage.POLICY,
                        rule_id="TOOL_CATALOGUE_CHECK",
                        repairable=False,
                        sanitized_detail=f"Tool '{tool.value}' is not registered.",
                    )
                ],
                read_ref=read_ref,
            )

        # 2. Enforce bounded read-call budget
        if self._call_counter > self._max_read_calls:
            return MCPToolResult(
                tool=tool.value,
                ok=False,
                violations=[
                    Violation(
                        code=ViolationCode.BUDGET_EXCEEDED,
                        stage=ViolationStage.POLICY,
                        rule_id="MCP_MAX_READ_CALLS",
                        repairable=False,
                        sanitized_detail=(
                            f"Read call budget exceeded (max {self._max_read_calls} calls)."
                        ),
                    )
                ],
                read_ref=read_ref,
            )

        # 3. Strip any client/LLM-supplied authority fields (server scope is authoritative)
        for forbidden_key in ("tenant_id", "branch_ids", "branch_id", "roles", "user_id"):
            raw_args.pop(forbidden_key, None)

        # 4. Validate pagination bounds if applicable
        limit = int(raw_args.get("limit", 50))
        offset = int(raw_args.get("offset", 0))
        if limit < 1 or offset < 0:
            return MCPToolResult(
                tool=tool.value,
                ok=False,
                violations=[
                    Violation(
                        code=ViolationCode.INVALID_ARGUMENTS,
                        stage=ViolationStage.SCHEMA,
                        rule_id="MCP_PAGINATION_BOUNDS",
                        repairable=True,
                        sanitized_detail="Pagination requires limit >= 1 and offset >= 0.",
                    )
                ],
                read_ref=read_ref,
            )
        clamped_limit = min(limit, MAX_READ_LIMIT)
        sanitized_args = {**raw_args, "limit": clamped_limit, "offset": offset}

        # 5. Mandatory Policy Enforcement BEFORE read (BE2 PolicyService boundary)
        decision = self._policy_service.authorize_read(
            ctx.policy,
            ctx.principal,
            ctx.scope,
            tool.value,
            sanitized_args,
        )
        if not decision.allowed:
            violations = decision.violations or [
                Violation(
                    code=ViolationCode.UNAUTHORIZED_TOOL,
                    stage=ViolationStage.POLICY,
                    rule_id="BEFORE_READ_DEFAULT_DENY",
                    repairable=False,
                    sanitized_detail=f"Read tool '{tool.value}' denied by effective policy.",
                )
            ]
            return MCPToolResult(
                tool=tool.value,
                ok=False,
                violations=violations,
                read_ref=read_ref,
            )

        # 6. Execute scoped backend read + defense-in-depth scope filtering
        if tool == ReadToolName.INSPECT_SCHEMA:
            schema_data = self._backend.inspect_schema(
                ctx.conn,
                ctx.principal,
                ctx.scope,
                import_id=raw_args.get("import_id"),
            )
            return MCPToolResult(
                tool=tool.value,
                ok=True,
                data={"schema": schema_data},
                row_count=1,
                read_ref=read_ref,
            )

        if tool == ReadToolName.SEARCH_ORDERS:
            rows = self._backend.search_orders(
                ctx.conn,
                ctx.principal,
                ctx.scope,
                limit=clamped_limit,
                offset=offset,
            )
            safe_rows = _filter_scoped_records(rows, ctx.scope)
            return MCPToolResult(
                tool=tool.value,
                ok=True,
                data={"orders": safe_rows[:clamped_limit]},
                row_count=len(safe_rows[:clamped_limit]),
                truncated=len(safe_rows) > clamped_limit or limit > MAX_READ_LIMIT,
                read_ref=read_ref,
            )

        if tool == ReadToolName.SEARCH_PAYMENTS:
            rows = self._backend.search_payments(
                ctx.conn,
                ctx.principal,
                ctx.scope,
                limit=clamped_limit,
                offset=offset,
            )
            safe_rows = _filter_scoped_records(rows, ctx.scope)
            return MCPToolResult(
                tool=tool.value,
                ok=True,
                data={"payments": safe_rows[:clamped_limit]},
                row_count=len(safe_rows[:clamped_limit]),
                truncated=len(safe_rows) > clamped_limit or limit > MAX_READ_LIMIT,
                read_ref=read_ref,
            )

        if tool == ReadToolName.RECONCILE_RECORDS:
            recon = self._backend.reconcile_records(ctx.conn, ctx.principal, ctx.scope)
            raw_cases = recon.get("cases", [])
            safe_cases = (
                _filter_scoped_records(raw_cases, ctx.scope)
                if isinstance(raw_cases, list)
                else []
            )
            links = self._backend.list_eligible_links(ctx.conn, ctx.principal, ctx.scope)
            allowed_branches = set(ctx.scope.branch_ids)
            safe_links = [
                link.model_dump(mode="json")
                for link in links
                if link.branch_id in allowed_branches
            ]
            return MCPToolResult(
                tool=tool.value,
                ok=True,
                data={
                    "cases": safe_cases,
                    "eligible_links": safe_links,
                    "summary": recon.get("summary", {}),
                },
                row_count=len(safe_cases),
                read_ref=read_ref,
            )

        if tool == ReadToolName.GET_RECORD_EVIDENCE:
            ev_ids = raw_args.get("evidence_ids")
            ev_list = self._backend.get_record_evidence(
                ctx.conn,
                ctx.principal,
                ctx.scope,
                evidence_ids=ev_ids if isinstance(ev_ids, list) else None,
            )
            safe_ev = _filter_scoped_evidence(ev_list, ctx.scope)
            return MCPToolResult(
                tool=tool.value,
                ok=True,
                data={"evidence": [e.model_dump(mode="json") for e in safe_ev]},
                row_count=len(safe_ev),
                read_ref=read_ref,
            )

        if tool == ReadToolName.GET_BUSINESS_RULES:
            rules = self._backend.get_business_rules(ctx.principal, ctx.scope)
            return MCPToolResult(
                tool=tool.value,
                ok=True,
                data={"rules": rules},
                row_count=len(rules),
                read_ref=read_ref,
            )

        # GENERATE_RECONCILIATION_REPORT
        report = self._backend.generate_reconciliation_report(ctx.conn, ctx.principal, ctx.scope)
        return MCPToolResult(
            tool=tool.value,
            ok=True,
            data={"report": report},
            row_count=1,
            read_ref=read_ref,
        )
