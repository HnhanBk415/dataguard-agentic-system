"""Bounded EPCR repair loop: localization, Z3 Optimize, policy recheck, fresh simulation."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime

from dataguard.core.execution import RepairResult
from dataguard.core.interfaces import PolicyService
from dataguard.core.plan import Plan
from dataguard.core.policy_model import EffectivePolicy, PolicyDecision, Principal, TaskScope
from dataguard.core.settings import AppSettings
from dataguard.core.simulation import SimulationResult
from dataguard.repair.optimizer import solve
from dataguard.simulation.repair_session import PinnedRepairSession


@dataclass
class RepairLoopOutcome:
    """Result of running up to `max_iterations` bounded EPCR cycles on a pinned snapshot."""

    verified: bool
    final_plan: Plan
    final_decision: PolicyDecision
    final_simulation: SimulationResult | None
    repairs: list[RepairResult]


def run_repair_loop(
    *,
    initial_plan: Plan,
    pinned: PinnedRepairSession,
    policy: EffectivePolicy,
    principal: Principal,
    scope: TaskScope,
    policy_service: PolicyService,
    context: object,
    settings: AppSettings,
    simulated_at: datetime | None = None,
) -> RepairLoopOutcome:
    """Execute bounded EPCR loop: policy check -> fresh sandbox sim -> Z3 repair."""
    plan = initial_plan
    original = initial_plan
    repairs: list[RepairResult] = []
    excluded: list[dict] = []
    initial_violations = None

    while True:
        with closing(pinned.snapshot.clone()) as conn:
            decision = policy_service.check_plan(plan, policy, principal, scope, conn=conn)
        sim: SimulationResult | None = None
        if decision.allowed:
            sim = pinned.simulate_revision(
                plan, policy, principal, simulated_at=simulated_at
            )
        if sim is not None and sim.verified:
            return RepairLoopOutcome(
                verified=True,
                final_plan=plan,
                final_decision=decision,
                final_simulation=sim,
                repairs=repairs,
            )

        violations = sim.violations if sim else decision.violations
        if repairs:
            repairs[-1].remaining_violations = violations
        fatal = not violations or any(not v.repairable for v in violations)
        if fatal or len(repairs) >= settings.repair_max_iterations:
            return RepairLoopOutcome(
                verified=False,
                final_plan=plan,
                final_decision=decision,
                final_simulation=sim,
                repairs=repairs,
            )

        initial_violations = initial_violations or violations
        graph = pinned.analyze(original, policy)
        res = solve(
            original,
            graph,
            scope,
            policy,
            initial_violations,
            context,
            settings,
            excluded,
        )
        repairs.append(res)
        if res.repaired_plan is None or pinned.has_seen_plan(res.repaired_plan):
            return RepairLoopOutcome(
                verified=False,
                final_plan=plan,
                final_decision=decision,
                final_simulation=sim,
                repairs=repairs,
            )
        plan = res.repaired_plan


__all__ = ["RepairLoopOutcome", "run_repair_loop"]
