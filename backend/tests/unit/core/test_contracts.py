"""Strict validation tests for all BE-01A shared contracts and state transitions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from dataguard.core import (
    TOOL_CATALOGUE,
    ApprovalPackage,
    EligibleLink,
    Principal,
    ReadToolName,
    Role,
    RowChange,
    RowChangeOp,
    RunStatus,
    SimulationResult,
    TaskGoal,
    TaskScope,
    VersionStamp,
    WriteToolName,
    is_valid_run_transition,
)


def _principal(branches: list[str] | None = None) -> Principal:
    return Principal(
        user_id="acc_branch_ab",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=branches or ["A", "B"],
        permission_version=1,
    )


def _scope(branches: list[str] | None = None, tenant_id: str = "coffee-001") -> TaskScope:
    start = datetime(2026, 12, 9, 0, 0, tzinfo=UTC)
    end = start + timedelta(days=1)
    return TaskScope(
        task_id="TASK-001",
        tenant_id=tenant_id,
        branch_ids=branches or ["A"],
        date_start=start,
        date_end_exclusive=end,
        goals=[TaskGoal(goal_id="G1", description="Reconcile branch A orders", required=True)],
    )


def test_principal_and_scope_reject_tampering_and_extra_fields() -> None:
    p = _principal(["A"])
    valid_scope = _scope(["A"])
    valid_scope.validate_within_principal(p)

    # Branch escalation outside principal authority
    tampered_branch = _scope(["A", "B"])
    with pytest.raises(ValueError, match="exceed principal authority"):
        tampered_branch.validate_within_principal(p)

    # Tenant tampering
    tampered_tenant = _scope(["A"], tenant_id="other-tenant")
    with pytest.raises(ValueError, match="tenant_id"):
        tampered_tenant.validate_within_principal(p)

    # Naive timestamp rejected
    with pytest.raises(ValidationError, match="timezone-aware"):
        TaskScope(
            task_id="T1",
            tenant_id="coffee-001",
            branch_ids=["A"],
            date_start=datetime(2026, 12, 9, 0, 0),
            date_end_exclusive=datetime(2026, 12, 10, 0, 0),
            goals=[TaskGoal(goal_id="G1", description="Goal")],
        )

    # Extra field rejected
    with pytest.raises(ValidationError):
        Principal(
            user_id="u1",
            tenant_id="coffee-001",
            roles=[Role.REQUESTER],
            branch_ids=["A"],
            permission_version=1,
            is_superadmin=True,  # type: ignore[call-arg]
        )


def test_eligible_link_enforces_exact_remaining_bound() -> None:
    link = EligibleLink(
        payment_id="P100",
        order_id="A101",
        branch_id="A",
        evidence_ids=["EV-P100-A101"],
        max_amount_vnd=250_000,
        existing_allocated_vnd=50_000,
        remaining_bound_vnd=200_000,
    )
    assert link.remaining_bound_vnd == 200_000

    with pytest.raises(ValidationError, match="remaining_bound_vnd"):
        EligibleLink(
            payment_id="P100",
            order_id="A101",
            branch_id="A",
            evidence_ids=["EV-P100-A101"],
            max_amount_vnd=250_000,
            existing_allocated_vnd=50_000,
            remaining_bound_vnd=250_000,
        )


def test_failed_simulation_cannot_carry_approvable_diff() -> None:
    change = RowChange(
        table="orders",
        pk="A101",
        op=RowChangeOp.UPDATE,
        before={"payment_status": "Pending"},
        after={"payment_status": "Paid"},
        changed_fields=["payment_status"],
    )
    ok = SimulationResult(
        verified=True,
        plan_id="plan-1",
        revision=0,
        diff=[change],
        snapshot_id="snap-1",
        data_version=1,
    )
    assert len(ok.diff) == 1

    with pytest.raises(ValidationError, match="empty diff"):
        SimulationResult(
            verified=False,
            plan_id="plan-1",
            revision=0,
            diff=[change],
            snapshot_id="snap-1",
            data_version=1,
        )


def test_run_status_transitions_separate_approved_and_committed() -> None:
    assert is_valid_run_transition(RunStatus.PREPARING, RunStatus.AWAITING_APPROVAL)
    assert is_valid_run_transition(RunStatus.AWAITING_APPROVAL, RunStatus.APPROVED)
    assert is_valid_run_transition(RunStatus.APPROVED, RunStatus.COMMITTED)
    assert is_valid_run_transition(RunStatus.APPROVED, RunStatus.PARTIAL_COMPLETED)
    assert is_valid_run_transition(RunStatus.APPROVED, RunStatus.DRIFTED)

    # Cannot jump directly from AWAITING_APPROVAL to COMMITTED without APPROVED
    assert not is_valid_run_transition(RunStatus.AWAITING_APPROVAL, RunStatus.COMMITTED)
    # Terminal state COMMITTED cannot roll back or re-approve
    assert not is_valid_run_transition(RunStatus.COMMITTED, RunStatus.ROLLED_BACK)


def test_approval_package_excludes_decision_field() -> None:
    assert "approved" not in ApprovalPackage.model_fields
    assert "approver_id" not in ApprovalPackage.model_fields

    now = datetime.now(UTC)
    pkg = ApprovalPackage(
        package_id="PKG-1",
        run_id="RUN-1",
        plan_id="PLAN-1",
        revision=1,
        package_hash="hash-pkg",
        plan_hash="hash-plan",
        diff_hash="hash-diff",
        read_deps_hash="hash-deps",
        goal_refs=["G1"],
        requester_id="acc_branch_ab",
        tenant_id="coffee-001",
        branch_ids=["A"],
        versions=VersionStamp(
            data_version=1,
            policy_version="policy-v1",
            rule_version="rules-v1",
            evidence_version=1,
        ),
        db_identity="dataguard-demo-coffee-001",
        simulated_at=now,
        expires_at=now + timedelta(minutes=30),
    )
    assert pkg.canonical_hash()


def test_frozen_tool_catalogue_covers_all_required_tools() -> None:
    expected_read = {t.value for t in ReadToolName}
    expected_write = {t.value for t in WriteToolName}
    assert set(TOOL_CATALOGUE.keys()) == expected_read | expected_write
    assert "delete_payment" not in TOOL_CATALOGUE
    assert "execute_sql" not in TOOL_CATALOGUE
