"""Sprint 1 BE-04 integration tests: health, real seeded DB, LangGraph planner, and Harness."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from tests.fixtures.doubles import FakePolicyService, FakeReadBackend, FakeSimulationService
from tests.fixtures.fake_llm import FakeLLMClient

from dataguard.api.app import create_app
from dataguard.core import Principal, Role, RunStatus, ViolationCode
from dataguard.core.settings import load_settings
from dataguard.db.seed import file_sha256, seed_demo_database
from dataguard.harness import ExecutionHarness, RunStoreError
from dataguard.planner import LLMPlanProposal, PlannerAgent, ProposedAction

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
REF_NOW = datetime(2026, 12, 10, 9, 0, tzinfo=VN_TZ)


def _seed_temp_db(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    settings = load_settings()
    db_file = tmp_path / "s1_integration.sqlite"
    seed_res = seed_demo_database(
        db_file,
        settings.resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    return db_file, seed_res["raw_hashes"]


def _valid_branch_a_proposal() -> LLMPlanProposal:
    return LLMPlanProposal(
        actions=[
            ProposedAction(
                action_id="a1",
                tool="allocate_payment",
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
            ),
            ProposedAction(
                action_id="a2",
                tool="update_payment_status",
                args={"order_id": "A101", "status": "Paid"},
                depends_on=["a1"],
                evidence_ids=["EV-P100-A101"],
            ),
        ]
    )


def test_s1_happy_path_planner_policy_simulation_and_health_integration(tmp_path: Path) -> None:
    db_file, initial_raw_hashes = _seed_temp_db(tmp_path)
    initial_db_hash = file_sha256(db_file)

    # 1. Verify FastAPI /api/v1/health reports ready on the seeded DB
    client = TestClient(create_app(load_settings(db_path=db_file)))
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ready"

    # 2. Run full S1 prepare pipeline via LangGraph Planner + FakeLLM (TEST_ONLY) + Harness
    fake_llm = FakeLLMClient([_valid_branch_a_proposal()])
    assert fake_llm.TEST_ONLY is True

    policy_svc = FakePolicyService()
    sim_svc = FakeSimulationService(verified=True)
    planner = PlannerAgent(
        llm_client=fake_llm,
        read_backend=FakeReadBackend(),
        policy_service=policy_svc,
    )
    harness = ExecutionHarness(
        policy_service=policy_svc,
        simulation_service=sim_svc,
        planner=planner,
        db_path=db_file,
    )
    principal_ab = Principal(
        user_id="acc_branch_ab",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=["A", "B"],
        permission_version=1,
    )

    outcome = harness.prepare(
        principal_ab,
        query="Đối soát toàn bộ giao dịch ngày hôm qua của chi nhánh A. Không xóa giao dịch gốc.",
        import_ids=["IMP-POS-001", "IMP-BANK-001", "IMP-STL-001"],
        reference_now=REF_NOW,
        idempotency_key="s1-happy-1",
    )

    assert outcome.status == RunStatus.AWAITING_APPROVAL
    assert outcome.plan is not None
    assert outcome.package_hash is not None
    assert len(outcome.diff) == 1
    assert policy_svc.plan_check_calls == 1
    assert sim_svc.run_calls == 1

    # Verify branch C user cannot load this branch A run
    principal_c = Principal(
        user_id="acc_branch_c",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=["C"],
        permission_version=1,
    )
    try:
        harness.load_run(principal_c, outcome.run_id)
        raise AssertionError("Expected RunStoreError for out-of-scope branch C user")
    except RunStoreError as exc:
        assert exc.code == "RUN_NOT_FOUND"

    # Verify neither operational DB nor raw CSV fixtures changed
    assert file_sha256(db_file) == initial_db_hash
    raw_dir = load_settings().resolved_datasets_dir / "coffee_001" / "raw"
    for name, expected_hash in initial_raw_hashes.items():
        assert file_sha256(raw_dir / name) == expected_hash


def test_s1_denied_paths_scope_violation_and_invalid_tool_do_not_mutate_db(
    tmp_path: Path,
) -> None:
    db_file, _ = _seed_temp_db(tmp_path)
    initial_db_hash = file_sha256(db_file)

    policy_svc = FakePolicyService()
    sim_svc = FakeSimulationService(verified=True)
    fake_llm = FakeLLMClient(
        [
            LLMPlanProposal(
                actions=[
                    ProposedAction(
                        action_id="bad1",
                        tool="delete_payment",
                        args={"payment_id": "P100"},
                        evidence_ids=["EV-P100-A101"],
                    )
                ]
            )
        ]
    )
    planner = PlannerAgent(
        llm_client=fake_llm,
        read_backend=FakeReadBackend(),
        policy_service=policy_svc,
        max_validation_retries=1,
    )
    harness = ExecutionHarness(
        policy_service=policy_svc,
        simulation_service=sim_svc,
        planner=planner,
        db_path=db_file,
    )
    principal_a_only = Principal(
        user_id="acc_a",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=["A"],
        permission_version=1,
    )

    # Path 1: Out-of-scope branch B request -> SAFE_STOP before reads/LLM/simulation
    scope_denied = harness.prepare(
        principal_a_only,
        query="Đối soát chi nhánh B hôm qua",
        reference_now=REF_NOW,
    )
    assert scope_denied.status == RunStatus.SAFE_STOP
    assert scope_denied.diff == []
    assert scope_denied.package_hash is None
    assert sim_svc.run_calls == 0

    # Path 2: In-scope branch A but LLM keeps proposing destructive delete_payment -> FAILED
    invalid_tool = harness.prepare(
        principal_a_only,
        query="Đối soát chi nhánh A hôm qua",
        reference_now=REF_NOW,
    )
    assert invalid_tool.status == RunStatus.FAILED
    assert invalid_tool.plan is None
    assert invalid_tool.diff == []
    assert any(v.code == ViolationCode.UNKNOWN_TOOL for v in invalid_tool.violations)
    assert sim_svc.run_calls == 0

    assert file_sha256(db_file) == initial_db_hash
