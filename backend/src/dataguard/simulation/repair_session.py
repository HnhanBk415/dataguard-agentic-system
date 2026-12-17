"""Pinned-baseline multi-revision simulation session for EPCR repair verification (BE3 — BE-11)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any

from pydantic import Field, StrictInt

from dataguard.core.base import StrictModel, utc_now
from dataguard.core.interfaces import PolicyService
from dataguard.core.plan import Plan
from dataguard.core.policy_model import EffectivePolicy, Principal, TaskScope
from dataguard.core.simulation import SimulationResult
from dataguard.core.violation import (
    Violation,
    ViolationCode,
    ViolationSeverity,
    ViolationStage,
)
from dataguard.simulation.kernel import Simulator
from dataguard.simulation.resources import ResourceGraphAnalysis, analyze_plan_resources
from dataguard.simulation.sandbox import SandboxSnapshot
from dataguard.tools.registry import ToolRegistry, get_default_tool_registry
from dataguard.verification.verifier import BusinessVerifier


class RevisionSimRecord(StrictModel):
    """Audit/trace summary of one candidate plan revision simulated against a pinned baseline."""

    revision: StrictInt = Field(ge=0)
    plan_id: str = Field(min_length=1)
    plan_content_hash: str = Field(min_length=1)
    verified: bool
    violation_codes: list[str] = Field(default_factory=list)
    diff_count: StrictInt = Field(ge=0)
    snapshot_id: str = Field(min_length=1)
    data_version: StrictInt = Field(ge=0)
    effect_comparison: dict[str, Any] = Field(default_factory=dict)


def compare_revision_effects(
    prev_result: SimulationResult | None,
    curr_result: SimulationResult,
) -> dict[str, Any]:
    """Compare actual SQLite simulation outcomes between consecutive repair revisions."""
    curr_codes = sorted({v.code.value for v in curr_result.violations})
    curr_diff_keys = sorted({f"{c.table}:{c.pk}:{c.op.value}" for c in curr_result.diff})

    if prev_result is None:
        return {
            "baseline_revision": True,
            "resolved_violation_codes": [],
            "remaining_violation_codes": curr_codes,
            "new_violation_codes": curr_codes,
            "diff_keys_count": len(curr_diff_keys),
        }

    prev_codes = {v.code.value for v in prev_result.violations}
    curr_code_set = set(curr_codes)
    return {
        "baseline_revision": False,
        "resolved_violation_codes": sorted(prev_codes - curr_code_set),
        "remaining_violation_codes": sorted(prev_codes & curr_code_set),
        "new_violation_codes": sorted(curr_code_set - prev_codes),
        "diff_keys_count": len(curr_diff_keys),
    }


class PinnedRepairSession:
    """Pins one read-only SQLite baseline snapshot across all EPCR candidate revisions.

    Guarantees:
    - Every candidate revision executes on a fresh isolated in-memory clone of the exact
      same pinned baseline (never mutating the pinned baseline or operational DB).
    - Immutable backend-owned TaskScope goals cannot be dropped or altered across revisions.
    - Tracks candidate `content_hash` values so EPCR can detect and stop repair cycles.
    - Actual SQL/Python verification always runs; solver predictions never bypass simulation.
    """

    def __init__(
        self,
        db_path: Path | str,
        scope: TaskScope,
        *,
        policy_service: PolicyService | None = None,
        registry: ToolRegistry | None = None,
        verifier: BusinessVerifier | None = None,
    ) -> None:
        self._db_path = Path(db_path)
        self._scope = scope
        self._registry = registry or get_default_tool_registry()
        self._verifier = verifier or BusinessVerifier()
        self._simulator = Simulator(
            policy_service=policy_service,
            registry=self._registry,
            verifier=self._verifier,
        )
        self._snapshot = SandboxSnapshot(self._db_path)
        self._history: list[RevisionSimRecord] = []
        self._seen_content_hashes: set[str] = set()
        self._last_result: SimulationResult | None = None

    @property
    def snapshot(self) -> SandboxSnapshot:
        return self._snapshot

    @property
    def history(self) -> list[RevisionSimRecord]:
        return list(self._history)

    @property
    def seen_content_hashes(self) -> frozenset[str]:
        return frozenset(self._seen_content_hashes)

    def has_seen_plan(self, plan: Plan) -> bool:
        """Return True if an structurally identical plan (ignoring revision) was already tested."""
        return plan.content_hash() in self._seen_content_hashes

    def analyze(
        self,
        plan: Plan,
        policy: EffectivePolicy,
    ) -> ResourceGraphAnalysis:
        """Export scoped resource graph, balances, and eligible links from a fresh pinned clone."""
        clone = self._snapshot.clone()
        try:
            return analyze_plan_resources(
                clone,
                plan,
                policy,
                self._scope,
                registry=self._registry,
                snapshot_id=self._snapshot.snapshot_id,
            )
        finally:
            clone.close()

    def simulate_revision(
        self,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        *,
        simulated_at: datetime | None = None,
    ) -> SimulationResult:
        """Run full actual-state simulation on a fresh clone of the pinned baseline."""
        ts = simulated_at or utc_now()
        content_hash = plan.content_hash()

        # Guard immutable task_id & required goals before running candidate
        required_goal_ids = {g.goal_id for g in self._scope.goals if g.required}
        missing_goals = sorted(required_goal_ids - set(plan.goal_refs))
        if plan.task_id != self._scope.task_id or missing_goals:
            goal_viol = Violation(
                code=ViolationCode.GOAL_NOT_MET,
                stage=ViolationStage.VERIFICATION,
                severity=ViolationSeverity.HARD,
                rule_id="IMMUTABLE_TASK_GOALS",
                resource_keys=[f"goal:{gid}" for gid in missing_goals] or [f"task:{plan.task_id}"],
                magnitude=max(1, len(missing_goals)),
                repairable=False,
                sanitized_detail=(
                    "Candidate revision altered task_id or omitted required immutable goals."
                ),
            )
            result = SimulationResult(
                verified=False,
                plan_id=plan.plan_id,
                revision=plan.revision,
                violations=[goal_viol],
                diff=[],
                snapshot_id=self._snapshot.snapshot_id,
                data_version=self._snapshot.data_version,
                simulated_at=ts,
            )
        else:
            result = self._simulator.run(
                plan,
                policy,
                principal,
                self._scope,
                db_path=str(self._db_path),
                simulated_at=ts,
                pinned_snapshot=self._snapshot,
            )

        comparison = compare_revision_effects(self._last_result, result)
        self._history.append(
            RevisionSimRecord(
                revision=plan.revision,
                plan_id=plan.plan_id,
                plan_content_hash=content_hash,
                verified=result.verified,
                violation_codes=sorted({v.code.value for v in result.violations}),
                diff_count=len(result.diff),
                snapshot_id=result.snapshot_id,
                data_version=result.data_version,
                effect_comparison=comparison,
            )
        )
        self._seen_content_hashes.add(content_hash)
        self._last_result = result
        return result

    def close(self) -> None:
        self._snapshot.close()

    def __enter__(self) -> PinnedRepairSession:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        _ = (exc_type, exc_val, exc_tb)
        self.close()


__all__ = [
    "PinnedRepairSession",
    "RevisionSimRecord",
    "compare_revision_effects",
]
