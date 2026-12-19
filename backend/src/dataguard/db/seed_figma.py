"""Canonical Figma demo seed (PDF §5: run_7f3a2c + 4 status runs)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from dataguard.audit.chain import build_chained_event
from dataguard.audit.trail import _insert_audit_row
from dataguard.core.base import VersionStamp, canonical_json, sha256_canonical
from dataguard.core.contracts import WriteToolName
from dataguard.core.evidence import (
    EvidenceEligibility,
    EvidenceRelation,
    ProvenanceEdgeType,
    ProvenanceNodeType,
    SourceLocator,
)
from dataguard.core.execution import (
    ApprovalPackage,
    CommitReceipt,
    DiscrepancyCaseSummary,
    RepairCandidateSummary,
    RepairResult,
    RunOutcome,
    RunStageInfo,
    RunStatus,
    SolverStatus,
    TraceEvent,
)
from dataguard.core.plan import Action, ActionKind, Plan, PlanEdit
from dataguard.core.policy_model import (
    ActionDecision,
    EnforcementEvent,
    PolicyDecision,
    Principal,
    Role,
    TaskGoal,
    TaskScope,
)
from dataguard.core.simulation import (
    ActionTraceStep,
    DiffType,
    ResourceEffect,
    RowChange,
    SimulationResult,
)
from dataguard.core.violation import (
    EditOp,
    Violation,
    ViolationCode,
    ViolationSeverity,
    ViolationStage,
)
from dataguard.db.connection import get_connection
from dataguard.db.migrations import apply_migrations
from dataguard.db.seed import DEMO_TENANT_ID, _ensure_safe_reset_path

FIGMA_DB_ID = "dataguard-figma-demo"
FIGMA_SEED_TS = "2026-11-30T10:30:00+00:00"
FIGMA_DATA_VERSION = 41


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _seed_audit_events(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    branch_ids: list[str],
    events: list[TraceEvent],
) -> str:
    """Insert hash-chained audit_events rows for a seeded run and return the head hash."""
    prev_hash: str | None = None
    for idx, ev in enumerate(events, start=1):
        chained = build_chained_event(
            run_id=run_id,
            seq=idx,
            stage=ev.stage,
            event_type=ev.event_type,
            actor_id=ev.actor_id,
            timestamp=ev.timestamp,
            payload=dict(ev.payload),
            prev_hash=prev_hash,
        )
        _insert_audit_row(conn, event=chained, tenant_id=DEMO_TENANT_ID, branch_ids=branch_ids)
        prev_hash = chained.event_hash
    return prev_hash or _sha(f"audit-empty:{run_id}")


def _seed_main_awaiting_run(conn: sqlite3.Connection, target_db: Path) -> None:
    """Seed canonical Figma main run run_7f3a2c (AWAITING_APPROVAL, rev 2, 4 open cases)."""
    from dataguard.policy import DefaultPolicyService, load_business_rules_registry
    from dataguard.simulation import Simulator

    now = datetime.now(UTC)
    ts_prepare = now - timedelta(minutes=20)
    ts_repair = now - timedelta(minutes=18)
    expires_at = now + timedelta(hours=12)

    principal_a = Principal(
        user_id="acc_branch_ab",
        tenant_id=DEMO_TENANT_ID,
        roles=[Role.REQUESTER],
        branch_ids=["A", "B"],
        permission_version=1,
    )
    scope = TaskScope(
        task_id="TASK-7F3A2C",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
        date_start=datetime(2026, 11, 1, 0, 0, tzinfo=UTC),
        date_end_exclusive=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        allow_partial_completion=True,
        goals=[
            TaskGoal(
                goal_id="G-NOV-A",
                description="Đối soát đơn hàng và thanh toán tháng 11 chi nhánh A",
                required=True,
                target_entity_ids=["A101", "A102", "A103"],
            )
        ],
    )
    policy_service = DefaultPolicyService()
    effective_policy = policy_service.compile_effective_policy(principal_a, scope)
    policy_version = f"v{effective_policy.version}:{effective_policy.policy_hash[:12]}"
    rule_version = f"rules-v{load_business_rules_registry().version}"

    plan_v1 = Plan(
        plan_id="PLAN-7F3A2C-V1",
        task_id=scope.task_id,
        revision=1,
        goal_refs=["G-NOV-A"],
        source="planner",
        actions=[
            Action(
                action_id="a1_fix_branch",
                tool=WriteToolName.FIX_BRANCH.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A102", "branch_id": "A"},
                evidence_ids=["ev_8813"],
            ),
            Action(
                action_id="a2_alloc_a101",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 1_500_000},
                evidence_ids=["ev_8812"],
            ),
            Action(
                action_id="a3_alloc_a102",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 820_000},
                depends_on=["a1_fix_branch"],
                evidence_ids=["ev_8813"],
            ),
            Action(
                action_id="a4_alloc_a103",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 580_000},
                evidence_ids=["ev_8814"],
            ),
        ],
    )

    plan_v2 = Plan(
        plan_id="PLAN-7F3A2C-V2",
        task_id=scope.task_id,
        revision=2,
        goal_refs=["G-NOV-A"],
        source="epcr",
        actions=[
            Action(
                action_id="a1_fix_branch",
                tool=WriteToolName.FIX_BRANCH.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A102", "branch_id": "A"},
                evidence_ids=["ev_8813"],
            ),
            Action(
                action_id="a2_alloc_a101",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 1_500_000},
                evidence_ids=["ev_8812"],
            ),
            Action(
                action_id="a3_alloc_a102",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A102", "amount_vnd": 820_000},
                depends_on=["a1_fix_branch"],
                evidence_ids=["ev_8813"],
            ),
            Action(
                action_id="a4_alloc_a103",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 430_000},
                evidence_ids=["ev_8814"],
            ),
            Action(
                action_id="a5_paid_a101",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A101", "status": "Paid"},
                depends_on=["a2_alloc_a101"],
                evidence_ids=["ev_8812"],
            ),
            Action(
                action_id="a6_paid_a102",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A102", "status": "Paid"},
                depends_on=["a3_alloc_a102"],
                evidence_ids=["ev_8813"],
            ),
            Action(
                action_id="a7_paid_a103",
                tool=WriteToolName.UPDATE_PAYMENT_STATUS.value,
                kind=ActionKind.WRITE,
                args={"order_id": "A103", "status": "Paid"},
                depends_on=["a4_alloc_a103"],
                evidence_ids=["ev_8814"],
            ),
            Action(
                action_id="a8_mark_dup_p105",
                tool=WriteToolName.MARK_DUPLICATE.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P105", "duplicate_of": "P100"},
                evidence_ids=["ev_8815"],
            ),
        ],
    )

    v1_violation = Violation(
        code=ViolationCode.PAYMENT_OVER_ALLOCATED,
        stage=ViolationStage.SIMULATION,
        severity=ViolationSeverity.HARD,
        rule_id="R04_PAYMENT_BALANCE_CAP",
        action_id="a4_alloc_a103",
        resource_keys=["payment:P100"],
        repairable=True,
        sanitized_detail="Tổng phân bổ P100 = 2.900.000 ₫ vượt số dư 2.750.000 ₫ (vượt 150.000 ₫).",
    )
    decision_v1 = PolicyDecision(
        allowed=True,
        event=EnforcementEvent.AFTER_SIM_PLAN,
        policy_version=policy_version,
        action_decisions=[
            ActionDecision(action_id=a.action_id, tool=a.tool, allowed=True)
            for a in plan_v1.actions
        ],
    )
    sim_v1 = SimulationResult(
        plan_id=plan_v1.plan_id,
        revision=plan_v1.revision,
        snapshot_id="snap-7f3a2c-v1",
        verified=False,
        data_version=FIGMA_DATA_VERSION,
        diff_type=DiffType.PREDICTED,
        diff=[],
        violations=[v1_violation],
        trace=[
            ActionTraceStep(
                order_index=idx,
                action_id=a.action_id,
                tool=a.tool,
                status="FAILED" if a.action_id == "a4_alloc_a103" else "PASSED",
                pre_checks_passed=True,
                post_checks_passed=(a.action_id != "a4_alloc_a103"),
                always_invariants_passed=(a.action_id != "a4_alloc_a103"),
                resource_effects=(
                    [
                        ResourceEffect(
                            resource="payment:P100",
                            before_vnd=2_320_000,
                            delta_vnd=580_000,
                            after_vnd=2_900_000,
                            limit_vnd=2_750_000,
                            remaining_vnd=-150_000,
                        )
                    ]
                    if a.action_id == "a4_alloc_a103"
                    else []
                ),
            )
            for idx, a in enumerate(plan_v1.actions)
        ],
    )

    diff_v2 = [
        RowChange(
            table="orders",
            pk="A102",
            op="UPDATE",
            before={"branch_id": ""},
            after={"branch_id": "A"},
        ),
        RowChange(
            table="payment_allocations",
            pk="ALLOC-7F3A2C-A101",
            op="INSERT",
            before=None,
            after={
                "allocation_id": "ALLOC-7F3A2C-A101",
                "payment_id": "P100",
                "order_id": "A101",
                "amount_vnd": 1_500_000,
                "status": "Active",
            },
        ),
        RowChange(
            table="payment_allocations",
            pk="ALLOC-7F3A2C-A102",
            op="INSERT",
            before=None,
            after={
                "allocation_id": "ALLOC-7F3A2C-A102",
                "payment_id": "P100",
                "order_id": "A102",
                "amount_vnd": 820_000,
                "status": "Active",
            },
        ),
        RowChange(
            table="payment_allocations",
            pk="ALLOC-7F3A2C-A103",
            op="INSERT",
            before=None,
            after={
                "allocation_id": "ALLOC-7F3A2C-A103",
                "payment_id": "P100",
                "order_id": "A103",
                "amount_vnd": 430_000,
                "status": "Active",
            },
        ),
        RowChange(
            table="payment_duplicate_flags",
            pk="DUP-7F3A2C-P105",
            op="INSERT",
            before=None,
            after={
                "flag_id": "DUP-7F3A2C-P105",
                "payment_id": "P105",
                "duplicate_of": "P100",
            },
        ),
    ]
    decision_v2 = PolicyDecision(
        allowed=True,
        event=EnforcementEvent.AFTER_SIM_PLAN,
        policy_version=policy_version,
        action_decisions=[
            ActionDecision(action_id=a.action_id, tool=a.tool, allowed=True)
            for a in plan_v2.actions
        ],
    )
    sim_service = Simulator(policy_service=policy_service)
    real_sim_v2 = sim_service.run(plan_v2, effective_policy, principal_a, scope, db_path=target_db)
    if real_sim_v2.verified and real_sim_v2.diff:
        sim_v2 = real_sim_v2
        diff_v2 = list(real_sim_v2.diff)
    else:
        sim_v2 = SimulationResult(
            plan_id=plan_v2.plan_id,
            revision=plan_v2.revision,
            snapshot_id="snap-7f3a2c-v2",
            verified=True,
            data_version=FIGMA_DATA_VERSION,
            diff_type=DiffType.PREDICTED,
            diff=diff_v2,
            violations=[],
            trace=[
                ActionTraceStep(
                    order_index=0,
                    action_id="a1_fix_branch",
                    tool=WriteToolName.FIX_BRANCH.value,
                    status="PASSED",
                    pre_checks_passed=True,
                    post_checks_passed=True,
                    always_invariants_passed=True,
                ),
                ActionTraceStep(
                    order_index=1,
                    action_id="a2_alloc_a101",
                    tool=WriteToolName.ALLOCATE_PAYMENT.value,
                    status="PASSED",
                    pre_checks_passed=True,
                    post_checks_passed=True,
                    always_invariants_passed=True,
                    resource_effects=[
                        ResourceEffect(
                            resource="payment:P100",
                            before_vnd=0,
                            delta_vnd=1_500_000,
                            after_vnd=1_500_000,
                            limit_vnd=2_750_000,
                            remaining_vnd=1_250_000,
                        )
                    ],
                ),
                ActionTraceStep(
                    order_index=2,
                    action_id="a3_alloc_a102",
                    tool=WriteToolName.ALLOCATE_PAYMENT.value,
                    status="PASSED",
                    pre_checks_passed=True,
                    post_checks_passed=True,
                    always_invariants_passed=True,
                    resource_effects=[
                        ResourceEffect(
                            resource="payment:P100",
                            before_vnd=1_500_000,
                            delta_vnd=820_000,
                            after_vnd=2_320_000,
                            limit_vnd=2_750_000,
                            remaining_vnd=430_000,
                        )
                    ],
                ),
                ActionTraceStep(
                    order_index=3,
                    action_id="a4_alloc_a103",
                    tool=WriteToolName.ALLOCATE_PAYMENT.value,
                    status="PASSED",
                    pre_checks_passed=True,
                    post_checks_passed=True,
                    always_invariants_passed=True,
                    resource_effects=[
                        ResourceEffect(
                            resource="payment:P100",
                            before_vnd=2_320_000,
                            delta_vnd=430_000,
                            after_vnd=2_750_000,
                            limit_vnd=2_750_000,
                            remaining_vnd=0,
                        )
                    ],
                ),
                ActionTraceStep(
                    order_index=4,
                    action_id="a5_mark_dup_p105",
                    tool=WriteToolName.MARK_DUPLICATE.value,
                    status="PASSED",
                    pre_checks_passed=True,
                    post_checks_passed=True,
                    always_invariants_passed=True,
                ),
            ],
        )

    adjust_edit = PlanEdit(
        op=EditOp.ADJUST,
        target_action_id="a4_alloc_a103",
        replacement_actions=[
            Action(
                action_id="a4_alloc_a103",
                tool=WriteToolName.ALLOCATE_PAYMENT.value,
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A103", "amount_vnd": 430_000},
                evidence_ids=["ev_8814"],
            )
        ],
        evidence_ids=["ev_8814"],
        reason="Điều chỉnh phân bổ A103 từ 580.000 ₫ xuống 430.000 ₫ khớp số dư P100",
        cost=1,
    )
    repair_v2 = RepairResult(
        status=SolverStatus.OPTIMAL,
        original_revision=1,
        repaired_revision=2,
        edits=[adjust_edit],
        remaining_violations=[],
        attempts=1,
        elapsed_ms=42,
        reason="EPCR Z3 Optimize điều chỉnh a4_alloc_a103 khớp số dư P100 (2.750.000 ₫)",
        repaired_plan=plan_v2,
        candidates=[
            RepairCandidateSummary(
                label="Điều chỉnh a4_alloc_a103 xuống 430.000 ₫ (tối ưu)",
                op=EditOp.ADJUST,
                edits=[adjust_edit],
                orders_fully_paid=3,
                total_target_orders=3,
                feasible=True,
                selected=True,
            ),
            RepairCandidateSummary(
                label="Bỏ bước a4_alloc_a103 khỏi kế hoạch",
                op=EditOp.REMOVE,
                edits=[],
                orders_fully_paid=2,
                total_target_orders=3,
                feasible=True,
                selected=False,
                rejection_reason="Đạt ít đơn đối soát hơn phương án ADJUST (2/3 vs 3/3)",
            ),
        ],
        chosen_index=0,
    )

    from dataguard.execution.approval import (
        compute_approval_package_hash,
        compute_diff_hash,
        compute_read_deps_hash,
    )

    versions = VersionStamp(
        data_version=sim_v2.data_version,
        schema_version="domain-0002",
        policy_version=policy_version,
        rule_version=rule_version,
        evidence_version=1,
    )
    plan_hash = plan_v2.canonical_hash()
    diff_hash = compute_diff_hash(sim_v2)
    read_deps_hash = compute_read_deps_hash(sim_v2)
    pkg_hash = compute_approval_package_hash(
        run_id="run_7f3a2c",
        plan=plan_v2,
        simulation=sim_v2,
        requester_id="acc_branch_ab",
        scope=scope,
        versions=versions,
        db_identity=FIGMA_DB_ID,
    )
    pkg = ApprovalPackage(
        package_id="pkg-7f3a2c-v2",
        run_id="run_7f3a2c",
        plan_id=plan_v2.plan_id,
        revision=2,
        package_hash=pkg_hash,
        plan_hash=plan_hash,
        diff_hash=diff_hash,
        read_deps_hash=read_deps_hash,
        goal_refs=["G-NOV-A"],
        requester_id="acc_branch_ab",
        tenant_id=DEMO_TENANT_ID,
        branch_ids=["A"],
        versions=versions,
        db_identity=FIGMA_DB_ID,
        simulated_at=sim_v2.simulated_at,
        expires_at=expires_at,
    )

    trace_events = [
        TraceEvent(
            event_id="evt-7f3a2c-1",
            run_id="run_7f3a2c",
            seq=1,
            stage="PLANNER",
            event_type="PLAN_PROPOSED",
            actor_id="acc_branch_ab",
            timestamp=ts_prepare,
            payload={"revision": 1, "action_count": len(plan_v1.actions)},
        ),
        TraceEvent(
            event_id="evt-7f3a2c-2",
            run_id="run_7f3a2c",
            seq=2,
            stage="REPAIR",
            event_type="EPCR_REPAIRED",
            actor_id="system",
            timestamp=ts_repair,
            payload={"revision": 2, "edit_op": "ADJUST", "target": "a4_alloc_a103"},
        ),
        TraceEvent(
            event_id="evt-7f3a2c-3",
            run_id="run_7f3a2c",
            seq=3,
            stage="APPROVAL",
            event_type="PACKAGE_READY",
            actor_id="system",
            timestamp=ts_repair,
            payload={"package_hash": pkg_hash, "allocated_vnd": 2_750_000},
        ),
    ]

    outcome = RunOutcome(
        run_id="run_7f3a2c",
        status=RunStatus.AWAITING_APPROVAL,
        revision=2,
        package_hash=pkg_hash,
        diff=diff_v2,
        violations=[],
        repairs=[repair_v2],
        cases=figma_demo_cases(),
        trace=trace_events,
        stages=[
            RunStageInfo(
                name="prepare",
                label="Chuẩn bị",
                status="DONE",
                actor="acc_branch_ab",
                at=ts_prepare,
            ),
            RunStageInfo(
                name="awaiting_approval",
                label="Chờ duyệt",
                status="ACTIVE",
                actor="mgr_branch_a",
                at=ts_repair,
            ),
        ],
    )

    req_payload = {
        "query": "Đối soát đơn hàng và thanh toán tháng 11 chi nhánh A",
        "import_ids": ["IMP-NOV-ORD", "IMP-NOV-PAY", "IMP-NOV-STL"],
        "branch_ids": ["A"],
        "date_start": "2026-11-01T00:00:00+07:00",
        "date_end_exclusive": "2026-12-01T00:00:00+07:00",
        "allow_partial_completion": True,
    }
    snap_payload = {
        "scope": scope.model_dump(mode="json"),
        "source_relationship": "INDEPENDENT_SYSTEMS",
        "sources": [
            {
                "import_id": "IMP-NOV-ORD",
                "filename": "orders_nov_branch_a.csv",
                "entity": "orders",
                "row_count": 1208,
                "ready": True,
            },
            {
                "import_id": "IMP-NOV-PAY",
                "filename": "payments_nov.sqlite",
                "entity": "payments",
                "row_count": 964,
                "ready": True,
            },
            {
                "import_id": "IMP-NOV-STL",
                "filename": "settlements_nov.xlsx",
                "entity": "settlement_records",
                "row_count": 412,
                "ready": True,
            },
        ],
        "orders": {
            "A101": 1_500_000,
            "A102": 820_000,
            "A103": 430_000,
            "A104": 640_000,
            "A105": 1_200_000,
            "A106": 1_200_000,
            "A107": 385_000,
            "A108": 2_245_000,
        },
        "payments": {
            "P100": 2_750_000,
            "P101": 1_200_000,
            "P102": 370_000,
            "P103": 2_245_000,
            "P105": 2_750_000,
        },
        "links": [
            {
                "payment_id": "P100",
                "order_id": "A101",
                "max_amount_vnd": 1_500_000,
                "settlement_row": "STL-18",
                "evidence_ids": ["ev_8812"],
            },
            {
                "payment_id": "P100",
                "order_id": "A102",
                "max_amount_vnd": 820_000,
                "settlement_row": "STL-19",
                "evidence_ids": ["ev_8813"],
            },
            {
                "payment_id": "P100",
                "order_id": "A103",
                "max_amount_vnd": 430_000,
                "settlement_row": "STL-20",
                "evidence_ids": ["ev_8814"],
            },
        ],
        "evidence": ["ev_8812", "ev_8813", "ev_8814", "ev_8815"],
        "baseline_allocated": 0,
    }

    conn.execute(
        """
        INSERT OR IGNORE INTO workflow_runs (
            run_id, parent_run_id, tenant_id, requester_id, branch_ids_json,
            status, revision, plan_json, scope_json, policy_json, simulation_json,
            idempotency_key, input_hash, package_hash,
            outcome_json, created_at, updated_at
        ) VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "run_7f3a2c",
            DEMO_TENANT_ID,
            "acc_branch_ab",
            json.dumps(["A"]),
            RunStatus.AWAITING_APPROVAL.value,
            2,
            plan_v2.model_dump_json(),
            scope.model_dump_json(),
            decision_v2.model_dump_json(),
            sim_v2.model_dump_json(),
            "seed-run_7f3a2c",
            sha256_canonical(req_payload),
            pkg_hash,
            outcome.model_dump_json(),
            ts_prepare.isoformat(),
            ts_repair.isoformat(),
        ),
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO run_inputs (run_id, request_json, snapshot_json)
        VALUES (?, ?, ?)
        """,
        ("run_7f3a2c", json.dumps(req_payload), json.dumps(snap_payload)),
    )
    conn.executemany(
        """
        INSERT OR IGNORE INTO run_revisions (
            run_id, revision, plan_json, decision_json, simulation_json
        ) VALUES (?, ?, ?, ?, ?)
        """,
        [
            (
                "run_7f3a2c",
                1,
                plan_v1.model_dump_json(),
                decision_v1.model_dump_json(),
                sim_v1.model_dump_json(),
            ),
            (
                "run_7f3a2c",
                2,
                plan_v2.model_dump_json(),
                decision_v2.model_dump_json(),
                sim_v2.model_dump_json(),
            ),
        ],
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO approval_packages (
            package_id, package_hash, run_id, plan_id, revision,
            plan_hash, diff_hash, read_deps_hash, goal_refs_json,
            requester_id, tenant_id, branch_ids_json, versions_json,
            db_identity, simulated_at, expires_at, invalidated, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
        """,
        (
            pkg.package_id,
            pkg_hash,
            pkg.run_id,
            pkg.plan_id,
            pkg.revision,
            pkg.plan_hash,
            pkg.diff_hash,
            pkg.read_deps_hash,
            json.dumps(pkg.goal_refs),
            pkg.requester_id,
            pkg.tenant_id,
            json.dumps(pkg.branch_ids),
            pkg.versions.model_dump_json(),
            pkg.db_identity,
            pkg.simulated_at.isoformat(),
            pkg.expires_at.isoformat(),
            ts_repair.isoformat(),
        ),
    )
    _seed_audit_events(conn, run_id="run_7f3a2c", branch_ids=["A"], events=trace_events)


def _seed_auxiliary_runs(conn: sqlite3.Connection) -> None:
    """Seed the 4 auxiliary status runs from PDF §5 (run_5d02, run_7f40, run_4c77, run_6b19)."""
    ts_oct = datetime(2026, 11, 2, 11, 10, tzinfo=UTC)
    ts_nov = datetime(2026, 11, 28, 9, 15, tzinfo=UTC)

    aux_runs: list[tuple[str, str, RunOutcome, dict[str, Any], dict[str, Any]]] = [
        (
            "run_5d02",
            "acc_branch_ab",
            RunOutcome(
                run_id="run_5d02",
                status=RunStatus.SAFE_STOP,
                revision=1,
                violations=[
                    Violation(
                        code=ViolationCode.BUDGET_EXCEEDED,
                        stage=ViolationStage.POLICY,
                        severity=ViolationSeverity.HARD,
                        rule_id="R-BUDGET-03",
                        repairable=False,
                        sanitized_detail=(
                            "Hoàn tiền tháng 10 vượt hạn mức 2.400.000 ₫ (R-BUDGET-03); "
                            "solver hết giờ."
                        ),
                    )
                ],
                trace=[
                    TraceEvent(
                        event_id="evt-5d02-1",
                        run_id="run_5d02",
                        seq=1,
                        stage="REPAIR",
                        event_type="EPCR_TIMEOUT",
                        actor_id="acc_branch_ab",
                        timestamp=ts_nov,
                        payload={"message": "Vượt hạn mức R-BUDGET-03 (2.400.000 ₫), dừng an toàn"},
                    )
                ],
                stages=[
                    RunStageInfo(
                        name="prepare",
                        label="Chuẩn bị",
                        status="DONE",
                        actor="acc_branch_ab",
                        at=ts_nov,
                    ),
                    RunStageInfo(
                        name="safe_stop",
                        label="Dừng an toàn",
                        status="FAILED",
                        actor="system",
                        at=ts_nov,
                    ),
                ],
            ),
            {
                "query": "Đối soát hoàn tiền tháng 10 chi nhánh A",
                "branch_ids": ["A"],
                "date_start": "2026-10-01T00:00:00+07:00",
                "date_end_exclusive": "2026-11-01T00:00:00+07:00",
                "allow_partial_completion": False,
            },
            {
                "sources": [],
                "orders": {"A090": 2_400_000},
                "payments": {"P090": 2_400_000},
                "links": [],
                "evidence": [],
                "baseline_allocated": 0,
            },
        ),
        (
            "run_7f40",
            "acc_branch_ab",
            RunOutcome(
                run_id="run_7f40",
                status=RunStatus.NEEDS_REVIEW,
                revision=0,
                clarifications=[
                    {
                        "field": "branch_ids",
                        "message": "Yêu cầu ghi 'các chi nhánh' chưa chỉ rõ mã chi nhánh cụ thể.",
                    },
                    {
                        "field": "date_range",
                        "message": "Cần xác nhận khoảng ngày chính xác thay cho 'tháng trước'.",
                    },
                ],
                trace=[
                    TraceEvent(
                        event_id="evt-7f40-1",
                        run_id="run_7f40",
                        seq=1,
                        stage="PLANNER",
                        event_type="CLARIFICATION_REQUIRED",
                        actor_id="acc_branch_ab",
                        timestamp=ts_nov,
                        payload={
                            "clarifications": [
                                {
                                    "field": "branch_ids",
                                    "message": "Chưa chỉ rõ chi nhánh cụ thể.",
                                },
                                {
                                    "field": "date_range",
                                    "message": "Cần xác nhận khoảng ngày cụ thể.",
                                },
                            ]
                        },
                    )
                ],
                stages=[
                    RunStageInfo(
                        name="prepare",
                        label="Chuẩn bị",
                        status="NEEDS_REVIEW",
                        actor="acc_branch_ab",
                        at=ts_nov,
                    )
                ],
            ),
            {
                "query": "Đối soát tháng trước cho các chi nhánh...",
                "branch_ids": ["A"],
                "date_start": "2026-10-01T00:00:00+07:00",
                "date_end_exclusive": "2026-11-01T00:00:00+07:00",
                "allow_partial_completion": False,
            },
            {
                "sources": [],
                "orders": {},
                "payments": {},
                "links": [],
                "evidence": [],
                "baseline_allocated": 0,
            },
        ),
        (
            "run_4c77",
            "acc_branch_ab",
            RunOutcome(
                run_id="run_4c77",
                status=RunStatus.DRIFTED,
                revision=1,
                violations=[
                    Violation(
                        code=ViolationCode.STATE_DRIFT_DETECTED,
                        stage=ViolationStage.COMMIT,
                        severity=ViolationSeverity.HARD,
                        rule_id="PRE_COMMIT_DRIFT_REVALIDATION",
                        resource_keys=["payment:P088"],
                        repairable=False,
                        sanitized_detail=(
                            "P088 đổi 3.900.000 → 3.750.000 sau khi duyệt; "
                            "phiên bản dữ liệu 37 → 39."
                        ),
                    )
                ],
                trace=[
                    TraceEvent(
                        event_id="evt-4c77-1",
                        run_id="run_4c77",
                        seq=1,
                        stage="COMMIT",
                        event_type="DRIFT_DETECTED",
                        actor_id="mgr_branch_a",
                        timestamp=ts_oct,
                        payload={
                            "data_version_expected": 37,
                            "data_version_actual": 39,
                            "drift_changes": [
                                {
                                    "table": "payments",
                                    "pk": "P088",
                                    "field": "amount_vnd",
                                    "at_approval": 3_900_000,
                                    "current": 3_750_000,
                                }
                            ],
                        },
                    )
                ],
                stages=[
                    RunStageInfo(
                        name="prepare",
                        label="Chuẩn bị",
                        status="DONE",
                        actor="acc_branch_ab",
                        at=ts_oct,
                    ),
                    RunStageInfo(
                        name="approval",
                        label="Chờ duyệt",
                        status="DONE",
                        actor="mgr_branch_a",
                        at=ts_oct,
                    ),
                    RunStageInfo(
                        name="drifted",
                        label="Dữ liệu đã đổi",
                        status="FAILED",
                        actor="system",
                        at=ts_oct,
                    ),
                ],
            ),
            {
                "query": "Đối soát settlement tháng 10 chi nhánh A",
                "branch_ids": ["A"],
                "date_start": "2026-10-01T00:00:00+07:00",
                "date_end_exclusive": "2026-11-01T00:00:00+07:00",
                "allow_partial_completion": True,
            },
            {
                "sources": [],
                "orders": {},
                "payments": {"P088": 3_750_000},
                "links": [],
                "evidence": [],
                "baseline_allocated": 0,
            },
        ),
        (
            "run_6b19",
            "acc_branch_ab",
            RunOutcome(
                run_id="run_6b19",
                status=RunStatus.COMMITTED,
                revision=1,
                package_hash="pkg_6b19_committed",
                receipt=CommitReceipt(
                    receipt_id="rcpt_6b19",
                    run_id="run_6b19",
                    package_hash="pkg_6b19_committed",
                    idempotency_key="idem_6b19_01",
                    committed_by="mgr_branch_a",
                    committed_at=ts_nov,
                    data_version_before=40,
                    data_version_after=41,
                    committed_diff=[
                        RowChange(
                            table="payment_allocations",
                            pk="ALLOC-6B19-W46",
                            op="INSERT",
                            before=None,
                            after={
                                "allocation_id": "ALLOC-6B19-W46",
                                "payment_id": "P088",
                                "order_id": "A088",
                                "amount_vnd": 5_120_000,
                                "status": "Active",
                            },
                        )
                    ],
                    status=RunStatus.COMMITTED,
                    audit_head_hash="hash_6b19_head",
                ),
                trace=[
                    TraceEvent(
                        event_id="evt-6b19-1",
                        run_id="run_6b19",
                        seq=1,
                        stage="COMMIT",
                        event_type="COMMIT_SUCCEEDED",
                        actor_id="mgr_branch_a",
                        timestamp=ts_nov,
                        payload={"allocated_vnd": 5_120_000, "title": "Phân bổ tuần 46"},
                    )
                ],
                stages=[
                    RunStageInfo(
                        name="prepare",
                        label="Chuẩn bị",
                        status="DONE",
                        actor="acc_branch_ab",
                        at=ts_nov,
                    ),
                    RunStageInfo(
                        name="committed",
                        label="Đã ghi sổ",
                        status="DONE",
                        actor="mgr_branch_a",
                        at=ts_nov,
                    ),
                ],
            ),
            {
                "query": "Phân bổ tuần 46 chi nhánh A (5.120.000 ₫)",
                "branch_ids": ["A"],
                "date_start": "2026-11-09T00:00:00+07:00",
                "date_end_exclusive": "2026-11-16T00:00:00+07:00",
                "allow_partial_completion": True,
            },
            {
                "sources": [],
                "orders": {"A088": 5_120_000},
                "payments": {"P088": 5_120_000},
                "links": [],
                "evidence": [],
                "baseline_allocated": 0,
            },
        ),
    ]

    for run_id, requester_id, outcome, req_payload, snap_payload in aux_runs:
        req_hash = sha256_canonical(req_payload)
        conn.execute(
            """
            INSERT OR IGNORE INTO workflow_runs (
                run_id, parent_run_id, tenant_id, requester_id, branch_ids_json,
                status, revision, idempotency_key, input_hash, package_hash,
                outcome_json, created_at, updated_at
            ) VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                DEMO_TENANT_ID,
                requester_id,
                json.dumps(["A"]),
                outcome.status.value,
                outcome.revision,
                f"seed-{run_id}",
                req_hash,
                outcome.package_hash,
                outcome.model_dump_json(),
                FIGMA_SEED_TS,
                FIGMA_SEED_TS,
            ),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO run_inputs (run_id, request_json, snapshot_json)
            VALUES (?, ?, ?)
            """,
            (run_id, json.dumps(req_payload), json.dumps(snap_payload)),
        )
        _seed_audit_events(conn, run_id=run_id, branch_ids=["A"], events=outcome.trace)


def seed_figma_demo_database(
    db_path: Path | str,
    *,
    reset: bool = False,
    allowed_reset_root: Path | None = None,
) -> dict[str, Any]:
    """Seed the canonical Figma demo scenario (PDF §5: run_7f3a2c + 4 auxiliary runs).

    Orders: A101 (1.5M), A102 (820k, empty branch_id), A103 (430k), A104 (640k),
    A105/A106 (1.2M ambiguous), A107 (385k), A108 (2.245M) + B201/C301 for scope tests.
    Payments: P100 (2.75M), P101 (1.2M), P102 (370k), P103 (2.245M), P105 (2.75M dup),
    P088 (3.75M drift).
    """
    target_db = Path(db_path)
    if reset:
        _ensure_safe_reset_path(target_db, allowed_reset_root)
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = Path(f"{target_db}{suffix}")
            if candidate.exists():
                candidate.unlink()

    conn = get_connection(target_db)
    try:
        applied = apply_migrations(conn, groups=("domain", "workflow"))
        existing = conn.execute("SELECT db_id FROM system_state WHERE id = 1").fetchone()
        if existing is not None:
            return {
                "seeded": False,
                "already_initialized": True,
                "profile": "figma",
                "db_path": str(target_db.resolve()),
                "applied_migrations": applied,
            }

        ord_hash = _sha("orders_nov_branch_a.csv:1208")
        pay_hash = _sha("payments_nov.sqlite:964")
        stl_hash = _sha("settlements_nov.xlsx:412")

        with conn:
            conn.execute(
                """
                INSERT INTO system_state (id, db_id, data_version, schema_version, updated_at)
                VALUES (1, ?, ?, 'domain-0002', ?)
                """,
                (FIGMA_DB_ID, FIGMA_DATA_VERSION, FIGMA_SEED_TS),
            )
            # Include '' placeholder branch so A102 can start empty while keeping FK ON
            conn.executemany(
                "INSERT INTO branches (branch_id, tenant_id, name, created_at) VALUES (?, ?, ?, ?)",
                [
                    ("", DEMO_TENANT_ID, "Chưa gán chi nhánh", FIGMA_SEED_TS),
                    ("A", DEMO_TENANT_ID, "Chi nhánh A - Quận 1", FIGMA_SEED_TS),
                    ("B", DEMO_TENANT_ID, "Chi nhánh B - Quận 3", FIGMA_SEED_TS),
                    ("C", DEMO_TENANT_ID, "Chi nhánh C - Thủ Đức", FIGMA_SEED_TS),
                ],
            )
            conn.executemany(
                """
                INSERT INTO imports (
                    import_id, tenant_id, source_type, filename, file_sha256,
                    schema_variant, mapping_version, mapping_status, row_count,
                    uploaded_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, 'confirmed', ?, 'acc_branch_ab', ?)
                """,
                [
                    (
                        "IMP-NOV-ORD",
                        DEMO_TENANT_ID,
                        "csv",
                        "orders_nov_branch_a.csv",
                        ord_hash,
                        "figma_nov_v1",
                        1208,
                        FIGMA_SEED_TS,
                    ),
                    (
                        "IMP-NOV-PAY",
                        DEMO_TENANT_ID,
                        "sqlite",
                        "payments_nov.sqlite",
                        pay_hash,
                        "figma_nov_v1",
                        964,
                        FIGMA_SEED_TS,
                    ),
                    (
                        "IMP-NOV-STL",
                        DEMO_TENANT_ID,
                        "xlsx",
                        "settlements_nov.xlsx",
                        stl_hash,
                        "figma_nov_v1",
                        412,
                        FIGMA_SEED_TS,
                    ),
                ],
            )
            conn.executemany(
                """
                INSERT INTO import_schemas (
                    import_id, source_version, file_sha256, table_name,
                    columns_json, branch_ids_json, header_row
                ) VALUES (?, 1, ?, ?, ?, ?, 1)
                """,
                [
                    (
                        "IMP-NOV-ORD",
                        ord_hash,
                        "orders",
                        json.dumps(
                            [
                                "order_id",
                                "branch_id",
                                "order_date",
                                "amount_vnd",
                                "currency",
                                "payment_status",
                            ]
                        ),
                        json.dumps(["A"]),
                    ),
                    (
                        "IMP-NOV-PAY",
                        pay_hash,
                        "payments",
                        json.dumps(
                            [
                                "provider_id",
                                "provider_txn_id",
                                "branch_scope",
                                "amount_vnd",
                                "currency",
                                "occurred_at",
                            ]
                        ),
                        json.dumps(["A"]),
                    ),
                    (
                        "IMP-NOV-STL",
                        stl_hash,
                        "Settlements",
                        json.dumps(
                            [
                                "settlement_ref",
                                "provider_txn_id",
                                "order_id",
                                "amount_vnd",
                                "branch_id",
                            ]
                        ),
                        json.dumps(["A"]),
                    ),
                ],
            )
            conn.executemany(
                """
                INSERT INTO mapping_versions (
                    mapping_id, import_id, version, mapping_json, status,
                    confirmed_by, confirmed_at
                ) VALUES (?, ?, 1, ?, 'confirmed', 'admin_coffee', ?)
                """,
                [
                    (
                        "MAP-NOV-ORD-V1",
                        "IMP-NOV-ORD",
                        canonical_json(
                            {
                                "source_version": 1,
                                "schema_variant": "figma_nov_v1",
                                "entity": "orders",
                                "column_mapping": {
                                    "order_id": "order_id",
                                    "branch_id": "branch_id",
                                    "order_date": "order_date",
                                    "amount_vnd": "amount_vnd",
                                    "currency": "currency",
                                    "payment_status": "payment_status",
                                },
                                "ignored_columns": [],
                            }
                        ),
                        FIGMA_SEED_TS,
                    ),
                    (
                        "MAP-NOV-PAY-V1",
                        "IMP-NOV-PAY",
                        canonical_json(
                            {
                                "source_version": 1,
                                "schema_variant": "figma_nov_v1",
                                "entity": "payments",
                                "column_mapping": {
                                    "provider_id": "provider_id",
                                    "provider_txn_id": "provider_txn_id",
                                    "branch_scope": "branch_scope",
                                    "amount_vnd": "amount_vnd",
                                    "currency": "currency",
                                    "occurred_at": "occurred_at",
                                },
                                "ignored_columns": [],
                            }
                        ),
                        FIGMA_SEED_TS,
                    ),
                    (
                        "MAP-NOV-STL-V1",
                        "IMP-NOV-STL",
                        canonical_json(
                            {
                                "source_version": 1,
                                "schema_variant": "figma_nov_v1",
                                "entity": "settlement_records",
                                "column_mapping": {
                                    "settlement_ref": "settlement_ref",
                                    "provider_txn_id": "provider_txn_id",
                                    "order_id": "order_id",
                                    "amount_vnd": "amount_vnd",
                                    "branch_id": "branch_id",
                                },
                                "ignored_columns": [],
                            }
                        ),
                        FIGMA_SEED_TS,
                    ),
                ],
            )

            # 8 pending November orders + B201/C301 for scope-isolation checks
            orders_data = [
                ("A101", "A", "2026-11-15", 1_500_000),
                ("A102", "", "2026-11-15", 820_000),
                ("A103", "A", "2026-11-15", 430_000),
                ("A104", "A", "2026-11-15", 640_000),
                ("A105", "A", "2026-11-15", 1_200_000),
                ("A106", "A", "2026-11-15", 1_200_000),
                ("A107", "A", "2026-11-15", 385_000),
                ("A108", "A", "2026-11-15", 2_245_000),
                ("B201", "B", "2026-11-15", 150_000),
                ("C301", "C", "2026-11-15", 180_000),
            ]
            conn.executemany(
                """
                INSERT INTO orders (
                    order_id, tenant_id, branch_id, order_date, amount_vnd,
                    currency, payment_status, row_version, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'VND', 'Pending', 1, ?)
                """,
                [
                    (oid, DEMO_TENANT_ID, br, dt, amt, FIGMA_SEED_TS)
                    for oid, br, dt, amt in orders_data
                ],
            )

            payments_data = [
                (
                    "P100",
                    "vnpay",
                    "TXN-VNPAY-P100",
                    "A",
                    2_750_000,
                    "Confirmed",
                    "2026-11-15T10:00:00+07:00",
                ),
                (
                    "P101",
                    "vnpay",
                    "TXN-VNPAY-P101",
                    "A",
                    1_200_000,
                    "Confirmed",
                    "2026-11-15T11:00:00+07:00",
                ),
                (
                    "P102",
                    "vnpay",
                    "TXN-VNPAY-P102",
                    "A",
                    370_000,
                    "Confirmed",
                    "2026-11-15T12:00:00+07:00",
                ),
                (
                    "P103",
                    "vnpay",
                    "TXN-VNPAY-P103",
                    "A",
                    2_245_000,
                    "Confirmed",
                    "2026-11-15T13:00:00+07:00",
                ),
                (
                    "P105",
                    "vnpay",
                    "TXN-VNPAY-P105",
                    "A",
                    2_750_000,
                    "Confirmed",
                    "2026-11-15T10:01:00+07:00",
                ),
                (
                    "P088",
                    "vnpay",
                    "TXN-VNPAY-P088",
                    "A",
                    3_750_000,
                    "Confirmed",
                    "2026-10-20T09:00:00+07:00",
                ),
                (
                    "P201",
                    "vnpay",
                    "TXN-VNPAY-P201",
                    "B",
                    150_000,
                    "Confirmed",
                    "2026-11-15T10:00:00+07:00",
                ),
                (
                    "P301",
                    "vnpay",
                    "TXN-VNPAY-P301",
                    "C",
                    180_000,
                    "Confirmed",
                    "2026-11-15T10:00:00+07:00",
                ),
            ]
            conn.executemany(
                """
                INSERT INTO payments (
                    payment_id, tenant_id, provider_id, provider_txn_id, branch_scope,
                    amount_vnd, currency, effective_status, occurred_at, source_version
                ) VALUES (?, ?, ?, ?, ?, ?, 'VND', ?, ?, 1)
                """,
                [
                    (pid, DEMO_TENANT_ID, prov, txn, br, amt, st, occ)
                    for pid, prov, txn, br, amt, st, occ in payments_data
                ],
            )

            # Source records for settlements rows 18..22 and duplicate payment P105
            source_rows = [
                (
                    "SR-STL-018",
                    "IMP-NOV-STL",
                    "A",
                    stl_hash,
                    "Settlements",
                    18,
                    "STL-18",
                    {
                        "settlement_ref": "STL-18",
                        "provider_txn_id": "TXN-VNPAY-P100",
                        "payment_id": "P100",
                        "order_id": "A101",
                        "amount_vnd": 1_500_000,
                        "branch_id": "A",
                    },
                ),
                (
                    "SR-STL-019",
                    "IMP-NOV-STL",
                    "A",
                    stl_hash,
                    "Settlements",
                    19,
                    "STL-19",
                    {
                        "settlement_ref": "STL-19",
                        "provider_txn_id": "TXN-VNPAY-P100",
                        "payment_id": "P100",
                        "order_id": "A102",
                        "amount_vnd": 820_000,
                        "branch_id": "A",
                    },
                ),
                (
                    "SR-STL-020",
                    "IMP-NOV-STL",
                    "A",
                    stl_hash,
                    "Settlements",
                    20,
                    "STL-20",
                    {
                        "settlement_ref": "STL-20",
                        "provider_txn_id": "TXN-VNPAY-P100",
                        "payment_id": "P100",
                        "order_id": "A103",
                        "amount_vnd": 430_000,
                        "branch_id": "A",
                        "gross_before_discount_vnd": 580_000,
                    },
                ),
                (
                    "SR-STL-021",
                    "IMP-NOV-STL",
                    "A",
                    stl_hash,
                    "Settlements",
                    21,
                    "STL-21",
                    {
                        "settlement_ref": "STL-21",
                        "provider_txn_id": "TXN-VNPAY-P101",
                        "payment_id": "P101",
                        "order_id": "",
                        "amount_vnd": 1_200_000,
                        "branch_id": "A",
                    },
                ),
                (
                    "SR-STL-022",
                    "IMP-NOV-STL",
                    "A",
                    stl_hash,
                    "Settlements",
                    22,
                    "STL-22",
                    {
                        "settlement_ref": "STL-22",
                        "provider_txn_id": "TXN-VNPAY-P102",
                        "payment_id": "P102",
                        "order_id": "A107",
                        "amount_vnd": 370_000,
                        "branch_id": "A",
                    },
                ),
                (
                    "SR-PAY-105",
                    "IMP-NOV-PAY",
                    "A",
                    pay_hash,
                    None,
                    105,
                    "P105",
                    {
                        "payment_id": "P105",
                        "duplicate_of": "P100",
                        "provider_id": "vnpay",
                        "provider_txn_id": "TXN-VNPAY-P105",
                        "branch_scope": "A",
                        "amount_vnd": 2_750_000,
                        "currency": "VND",
                        "occurred_at": "2026-11-15T10:01:00+07:00",
                    },
                ),
            ]
            # Add order & payment source records so resolve_selection works for seeded imports
            for idx, (oid, br, dt, amt) in enumerate(orders_data, start=1):
                if br in ("A", ""):
                    source_rows.append(
                        (
                            f"SR-ORD-{oid}",
                            "IMP-NOV-ORD",
                            "A",
                            ord_hash,
                            "orders",
                            idx,
                            oid,
                            {
                                "order_id": oid,
                                "branch_id": "A",
                                "order_date": f"{dt}T08:00:00+07:00",
                                "amount_vnd": amt,
                                "currency": "VND",
                                "payment_status": "Pending",
                            },
                        )
                    )
            for idx, (pid, prov, txn, br, amt, _st, occ) in enumerate(payments_data, start=1):
                if br == "A" and pid not in ("P105", "P088"):
                    source_rows.append(
                        (
                            f"SR-PAY-{pid}",
                            "IMP-NOV-PAY",
                            "A",
                            pay_hash,
                            "payments",
                            idx,
                            pid,
                            {
                                "payment_id": pid,
                                "provider_id": prov,
                                "provider_txn_id": txn,
                                "branch_scope": br,
                                "amount_vnd": amt,
                                "currency": "VND",
                                "occurred_at": occ,
                            },
                        )
                    )
            for srid, imp_id, br, shash, sheet, rnum, rpk, payload in source_rows:
                conn.execute(
                    """
                    INSERT INTO source_records (
                        source_record_id, import_id, tenant_id, branch_id, source_hash,
                        sheet_name, row_number, record_pk, raw_payload_json,
                        normalized_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        srid,
                        imp_id,
                        DEMO_TENANT_ID,
                        br,
                        shash,
                        sheet,
                        rnum,
                        rpk,
                        json.dumps(payload, sort_keys=True),
                        canonical_json(payload),
                        FIGMA_SEED_TS,
                    ),
                )

            ev_specs = [
                (
                    "ev_8812",
                    EvidenceRelation.SETTLEMENT_1_TO_N.value,
                    "Settlement dòng 18 xác nhận P100 phân bổ 1.500.000 ₫ cho đơn A101.",
                    "IMP-NOV-STL",
                    "SR-STL-018",
                    stl_hash,
                    SourceLocator(
                        source_id="IMP-NOV-STL",
                        source_type="xlsx",
                        source_hash=stl_hash,
                        sheet="Settlements",
                        row=18,
                        record_pk="STL-18",
                    ),
                    "P100",
                    "A101",
                    1_500_000,
                    EvidenceEligibility.VERIFIED_FOR_ALLOCATION.value,
                ),
                (
                    "ev_8813",
                    EvidenceRelation.SETTLEMENT_1_TO_N.value,
                    (
                        "Settlement dòng 19 xác nhận P100 phân bổ 820.000 ₫ "
                        "cho đơn A102 (chi nhánh A)."
                    ),
                    "IMP-NOV-STL",
                    "SR-STL-019",
                    stl_hash,
                    SourceLocator(
                        source_id="IMP-NOV-STL",
                        source_type="xlsx",
                        source_hash=stl_hash,
                        sheet="Settlements",
                        row=19,
                        record_pk="STL-19",
                    ),
                    "P100",
                    "A102",
                    820_000,
                    EvidenceEligibility.VERIFIED_FOR_ALLOCATION.value,
                ),
                (
                    "ev_8814",
                    EvidenceRelation.SETTLEMENT_1_TO_N.value,
                    (
                        "Settlement dòng 20 xác nhận P100 phân bổ 430.000 ₫ "
                        "cho đơn A103 (đã giảm 150.000 ₫ từ 580.000 ₫)."
                    ),
                    "IMP-NOV-STL",
                    "SR-STL-020",
                    stl_hash,
                    SourceLocator(
                        source_id="IMP-NOV-STL",
                        source_type="xlsx",
                        source_hash=stl_hash,
                        sheet="Settlements",
                        row=20,
                        record_pk="STL-20",
                    ),
                    "P100",
                    "A103",
                    430_000,
                    EvidenceEligibility.VERIFIED_FOR_ALLOCATION.value,
                ),
                (
                    "ev_8815",
                    EvidenceRelation.SOURCE_DUPLICATE.value,
                    "Thanh toán P105 (2.750.000 ₫) nghi trùng giao dịch với P100.",
                    "IMP-NOV-PAY",
                    "SR-PAY-105",
                    pay_hash,
                    SourceLocator(
                        source_id="IMP-NOV-PAY",
                        source_type="sqlite",
                        source_hash=pay_hash,
                        row=105,
                        record_pk="P105",
                    ),
                    "P105",
                    None,
                    2_750_000,
                    EvidenceEligibility.VERIFIED_FOR_ALLOCATION.value,
                ),
            ]
            for ev_id, rel, claim, imp_id, srid, shash, loc, pid, oid, bound, elig in ev_specs:
                conn.execute(
                    """
                    INSERT INTO evidence (
                        evidence_id, tenant_id, branch_scope_json, relation, claim,
                        source_id, source_record_id, source_hash, locator_json,
                        payment_id, order_id, amount_bound_vnd, classification,
                        allowed_uses_json, eligibility, evidence_version, revoked, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'financial_data', ?, ?, 1, 0, ?)
                    """,
                    (
                        ev_id,
                        DEMO_TENANT_ID,
                        json.dumps(["A"]),
                        rel,
                        claim,
                        imp_id,
                        srid,
                        shash,
                        loc.model_dump_json(),
                        pid,
                        oid,
                        bound,
                        json.dumps(["allocation", "reconciliation", "status_update", "review"]),
                        elig,
                        FIGMA_SEED_TS,
                    ),
                )
                edge_rows = [
                    (
                        f"ED-EXT-{srid}-{imp_id}",
                        DEMO_TENANT_ID,
                        ProvenanceEdgeType.EXTRACTED_FROM.value,
                        ProvenanceNodeType.SOURCE_RECORD.value,
                        srid,
                        ProvenanceNodeType.SOURCE.value,
                        imp_id,
                        FIGMA_SEED_TS,
                    ),
                ]
                for ent in dict.fromkeys(x for x in (oid, pid) if x):
                    edge_rows.append(
                        (
                            f"ED-REP-{srid}-{ent}",
                            DEMO_TENANT_ID,
                            ProvenanceEdgeType.REPRESENTS.value,
                            ProvenanceNodeType.SOURCE_RECORD.value,
                            srid,
                            ProvenanceNodeType.CANONICAL_ENTITY.value,
                            ent,
                            FIGMA_SEED_TS,
                        )
                    )
                    edge_rows.append(
                        (
                            f"ED-MAT-{ent}-{ev_id}",
                            DEMO_TENANT_ID,
                            ProvenanceEdgeType.MATCHED_BY.value,
                            ProvenanceNodeType.CANONICAL_ENTITY.value,
                            ent,
                            ProvenanceNodeType.EVIDENCE.value,
                            ev_id,
                            FIGMA_SEED_TS,
                        )
                    )
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO evidence_edges (
                        edge_id, tenant_id, edge_type, from_node_type, from_node_id,
                        to_node_type, to_node_id, version, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    edge_rows,
                )

            conn.executemany(
                """
                INSERT INTO settlement_records (
                    settlement_id, tenant_id, payment_id, order_id, amount_vnd,
                    source_record_id, evidence_id, eligibility, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'VERIFIED_FOR_ALLOCATION', ?)
                """,
                [
                    (
                        "STL-18",
                        DEMO_TENANT_ID,
                        "P100",
                        "A101",
                        1_500_000,
                        "SR-STL-018",
                        "ev_8812",
                        FIGMA_SEED_TS,
                    ),
                    (
                        "STL-19",
                        DEMO_TENANT_ID,
                        "P100",
                        "A102",
                        820_000,
                        "SR-STL-019",
                        "ev_8813",
                        FIGMA_SEED_TS,
                    ),
                    (
                        "STL-20",
                        DEMO_TENANT_ID,
                        "P100",
                        "A103",
                        430_000,
                        "SR-STL-020",
                        "ev_8814",
                        FIGMA_SEED_TS,
                    ),
                ],
            )

            # 4 review cases for Figma demo (CASE-031..CASE-034)
            conn.executemany(
                """
                INSERT INTO review_cases (
                    case_id, tenant_id, branch_id, order_id, payment_id,
                    discrepancy_type, reason_code, evidence_ids_json, status,
                    idempotency_key, created_at
                ) VALUES (?, ?, 'A', ?, ?, ?, ?, '[]', 'Open', ?, ?)
                """,
                [
                    (
                        "CASE-031",
                        DEMO_TENANT_ID,
                        "A104",
                        None,
                        "MISSING_PAYMENT",
                        "NO_PAYMENT_FOUND",
                        "seed-case-031",
                        FIGMA_SEED_TS,
                    ),
                    (
                        "CASE-032",
                        DEMO_TENANT_ID,
                        "A105",
                        "P101",
                        "AMBIGUOUS_MATCH",
                        "MULTIPLE_ORDERS_1200K",
                        "seed-case-032",
                        FIGMA_SEED_TS,
                    ),
                    (
                        "CASE-033",
                        DEMO_TENANT_ID,
                        "A107",
                        "P102",
                        "AMOUNT_MISMATCH",
                        "DIFF_15000_VND",
                        "seed-case-033",
                        FIGMA_SEED_TS,
                    ),
                    (
                        "CASE-034",
                        DEMO_TENANT_ID,
                        "A108",
                        "P103",
                        "MISSING_EVIDENCE",
                        "NO_SETTLEMENT_EVIDENCE",
                        "seed-case-034",
                        FIGMA_SEED_TS,
                    ),
                ],
            )

            # Link payment source records to canonical payments for resolve_selection
            conn.executemany(
                """
                INSERT OR IGNORE INTO payment_source_links (
                    link_id, tenant_id, payment_id, source_record_id,
                    verified_by_rule, created_at
                ) VALUES (?, ?, ?, ?, 'seed_figma_link', ?)
                """,
                [
                    (f"PSL-{pid}", DEMO_TENANT_ID, pid, srid, FIGMA_SEED_TS)
                    for pid, srid in [
                        ("P100", "SR-PAY-P100"),
                        ("P101", "SR-PAY-P101"),
                        ("P102", "SR-PAY-P102"),
                        ("P103", "SR-PAY-P103"),
                        ("P105", "SR-PAY-105"),
                    ]
                ],
            )

            _seed_auxiliary_runs(conn)

        with conn:
            _seed_main_awaiting_run(conn, target_db)

        return {
            "seeded": True,
            "already_initialized": False,
            "profile": "figma",
            "data_version": FIGMA_DATA_VERSION,
            "db_path": str(target_db.resolve()),
            "applied_migrations": applied,
        }
    finally:
        conn.close()


def figma_demo_cases() -> list[DiscrepancyCaseSummary]:
    """Canonical 4 unresolved cases of the Figma demo scenario (4.100.000 ₫)."""
    return [
        DiscrepancyCaseSummary(
            case_id="CASE-031",
            branch_id="A",
            discrepancy_type="MISSING_PAYMENT",
            order_id="A104",
            order_ids=["A104"],
            payment_id=None,
            amount_vnd=640_000,
            evidence_ids=[],
            status="Open",
        ),
        DiscrepancyCaseSummary(
            case_id="CASE-032",
            branch_id="A",
            discrepancy_type="AMBIGUOUS_MATCH",
            order_id="A105",
            order_ids=["A105", "A106"],
            payment_id="P101",
            amount_vnd=1_200_000,
            evidence_ids=[],
            status="Open",
        ),
        DiscrepancyCaseSummary(
            case_id="CASE-033",
            branch_id="A",
            discrepancy_type="AMOUNT_MISMATCH",
            order_id="A107",
            order_ids=["A107"],
            payment_id="P102",
            amount_vnd=15_000,
            evidence_ids=[],
            status="Open",
        ),
        DiscrepancyCaseSummary(
            case_id="CASE-034",
            branch_id="A",
            discrepancy_type="MISSING_EVIDENCE",
            order_id="A108",
            order_ids=["A108"],
            payment_id="P103",
            amount_vnd=2_245_000,
            evidence_ids=[],
            status="Open",
        ),
    ]
