"""Cross-engine Protocol interfaces frozen at BE-01A for parallel implementation."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any, Protocol

from .evidence import EligibleLink, Evidence
from .execution import ApprovalDecision, ApprovalPackage, CommitReceipt, RepairResult, RunOutcome
from .plan import Plan
from .policy_model import (
    EffectivePolicy,
    EnforcementEvent,
    PolicyDecision,
    Principal,
    SmtComparisonResult,
    TaskScope,
)
from .simulation import SimulationResult
from .violation import Violation


class DomainReadService(Protocol):
    """BE1 scoped read-only domain & evidence service (never mutates raw or operational DB)."""

    def search_orders(
        self,
        conn: sqlite3.Connection,
        principal: Principal,
        scope: TaskScope,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]: ...

    def search_payments(
        self,
        conn: sqlite3.Connection,
        principal: Principal,
        scope: TaskScope,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]: ...

    def get_evidence(
        self,
        conn: sqlite3.Connection,
        principal: Principal,
        scope: TaskScope,
        evidence_id: str,
    ) -> Evidence | None: ...

    def list_eligible_links(
        self,
        conn: sqlite3.Connection,
        principal: Principal,
        scope: TaskScope,
    ) -> list[EligibleLink]: ...


class PolicyService(Protocol):
    """BE2 policy compiler, SMT non-escalation checker, and runtime enforcement boundary."""

    def compile_effective_policy(
        self,
        principal: Principal,
        scope: TaskScope,
    ) -> EffectivePolicy: ...

    def compare_policy(
        self,
        parent: EffectivePolicy,
        child: EffectivePolicy,
    ) -> SmtComparisonResult: ...

    def authorize_read(
        self,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        tool: str,
        args: dict[str, Any],
    ) -> PolicyDecision: ...

    def check_plan(
        self,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        conn: sqlite3.Connection,
    ) -> PolicyDecision: ...

    def on_runtime_event(
        self,
        event: EnforcementEvent,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        payload: dict[str, Any],
    ) -> PolicyDecision: ...


class SimulationService(Protocol):
    """BE3 stateful sandbox simulator and shared execution kernel.

    Transaction ownership contract:
    - `run(...)` owns creation and disposal of its isolated in-memory SQLite snapshot.
    - `execute_plan(conn, ...)` NEVER opens, commits, or rolls back transactions; BE2 owns
      the `BEGIN IMMEDIATE` transaction boundary during commit.
    """

    def run(
        self,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        *,
        db_path: str,
        simulated_at: datetime | None = None,
    ) -> SimulationResult: ...

    def execute_plan(
        self,
        conn: sqlite3.Connection,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        *,
        simulated_at: datetime,
    ) -> SimulationResult: ...


class RepairService(Protocol):
    """BE4 Evidence-Grounded Policy-Constrained Plan Repair (EPCR) using real Z3 Optimize."""

    def repair(
        self,
        plan: Plan,
        policy: EffectivePolicy,
        scope: TaskScope,
        violations: list[Violation],
        eligible_links: list[EligibleLink],
        baseline_state: dict[str, Any],
    ) -> RepairResult: ...


class ExecutionService(Protocol):
    """BE2 approval package management, decision recording, and atomic commit controller."""

    def create_package(
        self,
        run_id: str,
        plan: Plan,
        simulation: SimulationResult,
        principal: Principal,
        scope: TaskScope,
    ) -> ApprovalPackage: ...

    def decide(
        self,
        run_id: str,
        package_hash: str,
        approver: Principal,
        approved: bool,
        reason: str,
    ) -> ApprovalDecision: ...

    def commit(
        self,
        run_id: str,
        package_hash: str,
        actor: Principal,
        idempotency_key: str,
    ) -> CommitReceipt: ...


class HarnessService(Protocol):
    """BE4 orchestration harness coordinating planner, policy, simulation, EPCR, and commit."""

    def prepare(
        self,
        principal: Principal,
        scope: TaskScope,
        query: str,
        import_ids: list[str],
        *,
        idempotency_key: str | None = None,
    ) -> RunOutcome: ...

    def load_run(self, principal: Principal, run_id: str) -> RunOutcome: ...

    def retry(self, principal: Principal, run_id: str) -> RunOutcome: ...
