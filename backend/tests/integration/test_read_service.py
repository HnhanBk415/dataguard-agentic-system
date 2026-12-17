"""SqliteReadBackend on the seeded demo DB, directly and behind the gateway and harness."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from tests.fixtures.doubles import FakePolicyService, FakeSimulationService
from tests.fixtures.fake_llm import FakeLLMClient

from dataguard.core import Principal, Role, RunStatus, TaskGoal, TaskScope
from dataguard.core.settings import load_settings
from dataguard.data_engine.read_service import SqliteReadBackend
from dataguard.db.connection import get_connection
from dataguard.db.seed import file_sha256, seed_demo_database
from dataguard.harness import ExecutionHarness
from dataguard.mcp.read_tools import MANDATORY_MCP_READ_TOOLS, ScopedReadContext, ScopedReadGateway
from dataguard.planner import LLMPlanProposal, PlannerAgent, ProposedAction

VN = ZoneInfo("Asia/Ho_Chi_Minh")
DAY = datetime(2026, 12, 9, tzinfo=VN)


def _principal(*branches: str) -> Principal:
    return Principal(
        user_id="u",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=list(branches),
        permission_version=1,
    )


def _scope(*branches: str, day: datetime = DAY) -> TaskScope:
    return TaskScope(
        task_id="t1",
        tenant_id="coffee-001",
        branch_ids=list(branches),
        date_start=day,
        date_end_exclusive=day.replace(day=day.day + 1),
        goals=[TaskGoal(goal_id="g1", description="reconcile")],
    )


def _branch_values(data: object) -> set[str]:
    """Every branch-like value anywhere in a tool result."""
    if isinstance(data, dict):
        found: set[str] = set()
        for k, v in data.items():
            if k in {"branch_id", "branch_scope", "branch_ids"}:
                found |= set(v) if isinstance(v, list) else {str(v)}
            found |= _branch_values(v)
        return found
    if isinstance(data, list):
        return set().union(*(_branch_values(v) for v in data)) if data else set()
    return set()


@pytest.fixture()
def seeded(tmp_path: Path) -> tuple[Path, SqliteReadBackend]:
    settings = load_settings()
    db = tmp_path / "read.sqlite"
    seed_demo_database(db, settings.resolved_datasets_dir, reset=True, allowed_reset_root=tmp_path)
    rules = settings.resolved_config_dir / "business_rules.yaml"
    return db, SqliteReadBackend(db, rules_path=rules)


def test_orders_and_payments_respect_branch_date_and_paging(seeded) -> None:
    _, backend = seeded
    a = _principal("A")
    orders = backend.search_orders(None, a, _scope("A"))
    assert [o["order_id"] for o in orders] == ["A101", "A102", "A103", "A104"]
    assert {o["branch_id"] for o in orders} == {"A"}
    assert backend.search_orders(None, a, _scope("A"), limit=2, offset=1)[0]["order_id"] == "A102"
    assert backend.search_orders(None, a, _scope("A", day=DAY.replace(day=10))) == []
    payments = backend.search_payments(None, a, _scope("A"))
    p100 = next(p for p in payments if p["payment_id"] == "P100")
    assert (p100["amount_vnd"], p100["source_row_count"]) == (600_000, 2)
    assert p100["reference_note"] == "Batch settlement A101-A103"
    assert "raw_payload_json" not in p100 and {p["branch_scope"] for p in payments} == {"A"}


def test_scope_beyond_principal_is_refused_before_any_read(seeded) -> None:
    _, backend = seeded
    with pytest.raises(PermissionError):
        backend.search_orders(None, _principal("A"), _scope("A", "B"))
    foreign = _scope("A").model_copy(update={"tenant_id": "other"})
    with pytest.raises(PermissionError):
        backend.list_eligible_links(None, _principal("A"), foreign)


def test_evidence_and_eligible_links_track_active_allocations(seeded) -> None:
    db, backend = seeded
    a, scope = _principal("A"), _scope("A")
    links = {(lk.payment_id, lk.order_id): lk for lk in backend.list_eligible_links(None, a, scope)}
    assert {k: v.remaining_bound_vnd for k, v in links.items()} == {
        ("P100", "A101"): 250_000,
        ("P100", "A102"): 200_000,
        ("P100", "A103"): 150_000,
        ("P101", "A104"): 200_000,
    }
    conn = get_connection(db)
    with conn:
        conn.execute(
            "INSERT INTO payment_allocations VALUES ('AL1','coffee-001','P100','A101',100000,"
            "'EV-P100-A101','k1','Active','2026-12-09T10:00:00+00:00')"
        )
    link = next(lk for lk in backend.list_eligible_links(conn, a, scope) if lk.order_id == "A101")
    assert (link.existing_allocated_vnd, link.remaining_bound_vnd) == (100_000, 150_000)
    conn.close()

    evidence = backend.get_record_evidence(
        None, a, scope, evidence_ids=["EV-P100-A101", "EV-P201-B201"]
    )
    assert [e.evidence_id for e in evidence] == ["EV-P100-A101"]
    assert evidence[0].capability.trusted and evidence[0].source_locator.row == 2
    assert backend.get_evidence(None, a, scope, "EV-P201-B201") is None


def test_reconcile_report_rules_and_schema_are_scoped(seeded) -> None:
    _, backend = seeded
    a, scope = _principal("A"), _scope("A")
    recon = backend.reconcile_records(None, a, scope)
    kinds = {(c["discrepancy_type"], c["order_id"] or c["payment_id"]) for c in recon["cases"]}
    assert kinds == {
        ("STATUS_MISMATCH", "A101"),
        ("STATUS_MISMATCH", "A102"),
        ("STATUS_MISMATCH", "A103"),
        ("STATUS_MISMATCH", "A104"),
        ("CONFIRMED_SOURCE_DUPLICATE", "P100"),
    }
    report = backend.generate_reconciliation_report(None, a, scope)
    assert (report["total_orders_vnd"], report["allocated_vnd"]) == (800_000, 0)
    rules = backend.get_business_rules(a, scope)
    assert len(rules) == 8 and {r["severity"] for r in rules} == {"HARD"}
    other = _scope("A").model_copy(update={"tenant_id": "x"})
    assert (
        backend.get_business_rules(_principal("A").model_copy(update={"tenant_id": "x"}), other)
        == []
    )
    # POS and bank imports span A, B and C; only the all-A settlement file is visible.
    visible = backend.inspect_schema(None, a, scope)["imports"]
    assert [(i["import_id"], i["columns"][0]) for i in visible] == [
        ("IMP-STL-001", "allocated_amount_vnd")
    ]
    every = backend.inspect_schema(None, _principal("A", "B", "C"), _scope("A", "B", "C"))
    assert [i["import_id"] for i in every["imports"]] == [
        "IMP-BANK-001",
        "IMP-POS-001",
        "IMP-STL-001",
    ]


def test_gateway_serves_all_read_tools_without_cross_branch_rows(seeded) -> None:
    db, backend = seeded
    before = file_sha256(db)
    policy = FakePolicyService()
    principal, scope = _principal("A"), _scope("A")
    ctx = ScopedReadContext(
        principal=principal, scope=scope, policy=policy.compile_effective_policy(principal, scope)
    )
    gateway = ScopedReadGateway(backend=backend, policy_service=policy)
    for tool in MANDATORY_MCP_READ_TOOLS:
        result = gateway.call_read_tool(ctx, tool.value, {"branch_ids": ["B"], "limit": 100})
        assert result.ok, tool
        assert not _branch_values(result.data) - {"A"}, tool
    assert file_sha256(db) == before


def test_harness_prepare_with_real_read_backend(seeded) -> None:
    db, backend = seeded
    before = file_sha256(db)
    policy, sim = FakePolicyService(), FakeSimulationService(verified=True)
    proposal = LLMPlanProposal(
        actions=[
            ProposedAction(
                action_id="a1",
                tool="allocate_payment",
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
            )
        ]
    )
    planner = PlannerAgent(
        llm_client=FakeLLMClient([proposal]), read_backend=backend, policy_service=policy
    )
    harness = ExecutionHarness(
        policy_service=policy, simulation_service=sim, planner=planner, db_path=db
    )
    outcome = harness.prepare(
        _principal("A", "B"),
        query="Đối soát toàn bộ giao dịch ngày hôm qua của chi nhánh A.",
        reference_now=datetime(2026, 12, 10, 9, 0, tzinfo=VN),
        idempotency_key="read-backend-1",
    )
    assert outcome.status == RunStatus.AWAITING_APPROVAL
    assert file_sha256(db) == before
