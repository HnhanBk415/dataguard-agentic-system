"""Unit tests for ScopedReadGateway, MCP read server (7 tools), and ScopedMCPClient."""

from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from tests.fixtures.doubles import FakePolicyService, FakeReadBackend

from dataguard.core import Principal, ReadToolName, Role, TaskGoal, TaskScope, ViolationCode
from dataguard.mcp import (
    MANDATORY_MCP_READ_TOOLS,
    ScopedMCPClient,
    ScopedReadContext,
    ScopedReadGateway,
    create_mcp_read_server,
)

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def _context(
    policy_service: FakePolicyService,
    *,
    branches: list[str] | None = None,
) -> ScopedReadContext:
    principal = Principal(
        user_id="acc_branch_ab",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=["A", "B"],
        permission_version=1,
    )
    scope = TaskScope(
        task_id="TASK-MCP-001",
        tenant_id="coffee-001",
        branch_ids=branches or ["A"],
        date_start=datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ),
        date_end_exclusive=datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
        goals=[TaskGoal(goal_id="G1", description="Reconcile A")],
    )
    policy = policy_service.compile_effective_policy(principal, scope)
    return ScopedReadContext(principal=principal, scope=scope, policy=policy)


def test_mcp_server_registers_exact_7_read_tools_and_zero_write_tools() -> None:
    policy_svc = FakePolicyService()
    backend = FakeReadBackend()
    gateway = ScopedReadGateway(backend=backend, policy_service=policy_svc)
    ctx = _context(policy_svc)

    server = create_mcp_read_server(gateway, ctx)
    tools = asyncio.run(server.list_tools())
    registered_names = {t.name for t in tools}

    expected = {t.value for t in MANDATORY_MCP_READ_TOOLS}
    assert len(expected) == 7
    assert registered_names == expected
    assert "allocate_payment" not in registered_names
    assert "update_payment_status" not in registered_names
    assert "delete_payment" not in registered_names
    assert "execute_sql" not in registered_names


def test_policy_checked_before_every_read_and_denial_blocks_backend() -> None:
    policy_svc = FakePolicyService(denied_read_tools={ReadToolName.SEARCH_ORDERS.value})
    backend = FakeReadBackend()
    gateway = ScopedReadGateway(backend=backend, policy_service=policy_svc)
    client = ScopedMCPClient(gateway, _context(policy_svc))

    result = client.search_orders(limit=20, offset=0)

    assert result.ok is False
    assert result.data == {}
    assert result.violations[0].code == ViolationCode.UNAUTHORIZED_TOOL
    assert policy_svc.read_auth_calls == ["search_orders"]
    assert backend.calls == []  # Backend was NEVER invoked after policy denial
    assert client.history[0].ok is False
    assert client.history[0].violation_codes == ["UNAUTHORIZED_TOOL"]


def test_write_and_unknown_tools_rejected_by_read_gateway() -> None:
    policy_svc = FakePolicyService()
    backend = FakeReadBackend()
    gateway = ScopedReadGateway(backend=backend, policy_service=policy_svc)
    client = ScopedMCPClient(gateway, _context(policy_svc))

    for forbidden in ("allocate_payment", "delete_payment", "execute_sql"):
        res = client.call(forbidden, {"order_id": "A101"})
        assert res.ok is False
        assert res.violations[0].code == ViolationCode.UNAUTHORIZED_TOOL

    assert backend.calls == []


def test_defense_in_depth_filters_cross_branch_leak_and_ignores_forged_args() -> None:
    policy_svc = FakePolicyService()
    backend = FakeReadBackend(simulate_buggy_unscoped_leak=True)
    gateway = ScopedReadGateway(backend=backend, policy_service=policy_svc)
    ctx = _context(policy_svc, branches=["A"])

    # Model attempts to inject branch_id='B' in args AND backend leaks B201/P201
    orders_res = gateway.call_read_tool(
        ctx,
        ReadToolName.SEARCH_ORDERS.value,
        {"branch_id": "B", "tenant_id": "other-tenant", "limit": 50},
    )
    payments_res = gateway.call_read_tool(ctx, ReadToolName.SEARCH_PAYMENTS.value, {})
    evidence_res = gateway.call_read_tool(ctx, ReadToolName.GET_RECORD_EVIDENCE.value, {})

    assert orders_res.ok is True
    assert all(r["branch_id"] == "A" for r in orders_res.data["orders"])
    assert "B201" not in {r["order_id"] for r in orders_res.data["orders"]}

    assert payments_res.ok is True
    assert all(r["branch_scope"] == "A" for r in payments_res.data["payments"])
    assert "P201" not in {r["payment_id"] for r in payments_res.data["payments"]}

    assert evidence_res.ok is True
    assert "EV-P201-B201" not in {e["evidence_id"] for e in evidence_res.data["evidence"]}


def test_pagination_bounds_and_max_read_budget_enforced() -> None:
    policy_svc = FakePolicyService()
    backend = FakeReadBackend()
    gateway = ScopedReadGateway(backend=backend, policy_service=policy_svc, max_read_calls=3)
    client = ScopedMCPClient(gateway, _context(policy_svc))

    bad_pag = client.search_orders(limit=0, offset=-1)
    assert bad_pag.ok is False
    assert bad_pag.violations[0].code == ViolationCode.INVALID_ARGUMENTS

    clamped = client.search_orders(limit=500, offset=0)
    assert clamped.ok is True
    assert clamped.truncated is True

    ok_third = client.get_business_rules()
    assert ok_third.ok is True

    # 4th call exceeds max_read_calls=3
    over_budget = client.search_payments()
    assert over_budget.ok is False
    assert over_budget.violations[0].code == ViolationCode.BUDGET_EXCEEDED
