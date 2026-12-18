"""Scoped Diff API service and Trace/Report adapters for BE4 and BE1 (BE3 — Sprint 2 BE-07)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from dataguard.api.schemas import PlanDiffResponse
from dataguard.core.execution import RunOutcome, RunStatus
from dataguard.core.policy_model import Principal
from dataguard.core.simulation import DiffType, RowChange, SimulationResult


class RunNotFoundOrOutOfScopeError(LookupError):
    """Raised when a run/revision does not exist or is outside the caller's authorized scope.

    Mapped to HTTP 404 (never 403) to prevent cross-branch existence leakage.
    """


def _filter_scoped_row_changes(
    changes: list[RowChange],
    allowed_branches: set[str],
) -> list[RowChange]:
    """Defense-in-depth filter ensuring no RowChange from an unauthorized branch can leak."""
    filtered: list[RowChange] = []
    for ch in changes:
        payload = ch.after if ch.after is not None else (ch.before or {})
        row_branch = payload.get("branch_id") or payload.get("branch_scope")
        if row_branch is not None and str(row_branch) not in allowed_branches:
            continue
        filtered.append(ch)
    return filtered


def _load_scoped_run_row(
    conn: sqlite3.Connection,
    principal: Principal,
    run_id: str,
) -> tuple[sqlite3.Row, set[str]]:
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'workflow_runs'"
    ).fetchone()
    if has_table is None:
        raise RunNotFoundOrOutOfScopeError("Run not found.")

    row = conn.execute(
        """
        SELECT run_id, tenant_id, branch_ids_json, requester_id, status, revision,
               simulation_json, outcome_json, package_hash
        FROM workflow_runs
        WHERE run_id = ?
        """,
        (run_id,),
    ).fetchone()
    if row is None:
        raise RunNotFoundOrOutOfScopeError("Run not found.")

    if str(row["tenant_id"]) != principal.tenant_id:
        raise RunNotFoundOrOutOfScopeError("Run not found.")

    try:
        run_branches = set(json.loads(str(row["branch_ids_json"])))
    except json.JSONDecodeError:
        run_branches = set()

    principal_branches = set(principal.branch_ids)
    if not run_branches or not run_branches.issubset(principal_branches):
        raise RunNotFoundOrOutOfScopeError("Run not found.")

    return row, principal_branches


def load_scoped_run_outcome(
    conn: sqlite3.Connection, principal: Principal, run_id: str
) -> RunOutcome:
    """Read a persisted outcome after verifying full access to the run's scope."""
    row, allowed_branches = _load_scoped_run_row(conn, principal, run_id)
    outcome = RunOutcome.model_validate_json(str(row["outcome_json"]))
    return outcome.model_copy(
        update={"diff": _filter_scoped_row_changes(outcome.diff, allowed_branches)}
    )


class SimulationDiffService:
    """Scoped reader serving `GET /api/v1/runs/{run_id}/plans/{rev}/diff` (BE3)."""

    def get_plan_diff(
        self,
        conn: sqlite3.Connection,
        principal: Principal,
        run_id: str,
        rev: int,
    ) -> PlanDiffResponse:
        row, allowed_branches = _load_scoped_run_row(conn, principal, run_id)
        stored_rev = int(row["revision"])
        run_status = RunStatus(str(row["status"]))

        if rev != stored_rev:
            prior = conn.execute(
                "SELECT simulation_json FROM run_revisions WHERE run_id=? AND revision=?",
                (run_id, rev),
            ).fetchone()
            if prior is None:
                raise RunNotFoundOrOutOfScopeError("Plan revision not found.")
            sim = SimulationResult.model_validate_json(prior[0]) if prior[0] else None
            return PlanDiffResponse(
                run_id=run_id,
                revision=rev,
                diff_type=DiffType.PREDICTED,
                verified=bool(sim and sim.verified),
                changes=_filter_scoped_row_changes(sim.diff, allowed_branches) if sim else [],
            )

        # 1. Committed run: authoritative committed_diff_json from commit_receipts
        if run_status in (RunStatus.COMMITTED, RunStatus.PARTIAL_COMPLETED):
            receipt_row = conn.execute(
                """
                SELECT committed_diff_json, status
                FROM commit_receipts
                WHERE run_id = ? AND tenant_id = ?
                ORDER BY committed_at DESC
                LIMIT 1
                """,
                (run_id, principal.tenant_id),
            ).fetchone()
            if receipt_row is not None:
                raw_changes = json.loads(str(receipt_row["committed_diff_json"]))
                changes = _filter_scoped_row_changes(
                    [RowChange.model_validate(item) for item in raw_changes],
                    allowed_branches,
                )
                return PlanDiffResponse(
                    run_id=run_id,
                    revision=rev,
                    diff_type=DiffType.COMMITTED,
                    verified=True,
                    changes=changes,
                )

        # 2. Predicted simulation result stored in simulation_json
        if row["simulation_json"]:
            sim = SimulationResult.model_validate_json(str(row["simulation_json"]))
            if sim.revision != rev:
                raise RunNotFoundOrOutOfScopeError("Plan revision not found.")
            changes = (
                _filter_scoped_row_changes(list(sim.diff), allowed_branches) if sim.verified else []
            )
            return PlanDiffResponse(
                run_id=run_id,
                revision=rev,
                diff_type=sim.diff_type,
                verified=sim.verified,
                changes=changes,
            )

        # 3. Fallback to persisted outcome_json (e.g. when simulation_json not separately stored)
        outcome = RunOutcome.model_validate_json(str(row["outcome_json"]))
        if outcome.revision != rev:
            raise RunNotFoundOrOutOfScopeError("Plan revision not found.")
        verified = run_status in (
            RunStatus.AWAITING_APPROVAL,
            RunStatus.APPROVED,
            RunStatus.NOTHING_TO_DO,
            RunStatus.COMMITTED,
            RunStatus.PARTIAL_COMPLETED,
        )
        changes = (
            _filter_scoped_row_changes(list(outcome.diff), allowed_branches) if verified else []
        )
        return PlanDiffResponse(
            run_id=run_id,
            revision=rev,
            diff_type=DiffType.PREDICTED,
            verified=verified,
            changes=changes,
        )


class SimulationTraceAdapter:
    """Scoped simulation trace and diff summary adapter for BE4 (trace) and BE1 (report)."""

    def __init__(self, diff_service: SimulationDiffService | None = None) -> None:
        self._diff_service = diff_service or SimulationDiffService()

    def get_scoped_simulation_trace(
        self,
        conn: sqlite3.Connection,
        principal: Principal,
        run_id: str,
    ) -> dict[str, Any]:
        """Return scoped simulation step trace, violations, and snapshot identity for BE4."""
        row, _allowed = _load_scoped_run_row(conn, principal, run_id)
        if not row["simulation_json"]:
            return {
                "run_id": run_id,
                "revision": int(row["revision"]),
                "verified": False,
                "diff_type": DiffType.PREDICTED.value,
                "snapshot_id": None,
                "data_version": None,
                "steps": [],
                "violations": [],
            }

        sim = SimulationResult.model_validate_json(str(row["simulation_json"]))
        return {
            "run_id": run_id,
            "revision": sim.revision,
            "verified": sim.verified,
            "diff_type": sim.diff_type.value,
            "snapshot_id": sim.snapshot_id,
            "data_version": sim.data_version,
            "simulated_at": sim.simulated_at.isoformat(),
            "steps": [step.model_dump(mode="json") for step in sim.trace],
            "violations": [v.model_dump(mode="json") for v in sim.violations],
        }

    def get_scoped_report_diff_summary(
        self,
        conn: sqlite3.Connection,
        principal: Principal,
        run_id: str,
    ) -> dict[str, Any]:
        """Return labeled COMMITTED vs SIMULATED_ONLY totals/outcomes for BE1 report service."""
        row, _allowed = _load_scoped_run_row(conn, principal, run_id)
        rev = int(row["revision"])
        diff_resp = self._diff_service.get_plan_diff(conn, principal, run_id, rev)

        basis = "COMMITTED" if diff_resp.diff_type == DiffType.COMMITTED else "SIMULATED_ONLY"
        allocated_by_order: dict[str, int] = {}
        status_by_order: dict[str, str] = {}
        review_cases_created: list[str] = []
        evidence_ids: set[str] = set()

        for ch in diff_resp.changes:
            after = ch.after or {}
            if ch.table == "payment_allocations" and after.get("status") == "Active":
                oid = str(after["order_id"])
                allocated_by_order[oid] = allocated_by_order.get(oid, 0) + int(after["amount_vnd"])
                if after.get("evidence_id"):
                    evidence_ids.add(str(after["evidence_id"]))
            elif ch.table == "orders" and after.get("payment_status"):
                status_by_order[ch.pk] = str(after["payment_status"])
            elif ch.table == "review_cases":
                review_cases_created.append(ch.pk)
                raw_ev = after.get("evidence_ids_json")
                if raw_ev:
                    try:
                        evidence_ids.update(str(e) for e in json.loads(str(raw_ev)))
                    except json.JSONDecodeError:
                        pass

        return {
            "run_id": run_id,
            "revision": rev,
            "basis": basis,
            "verified": diff_resp.verified,
            "total_allocated_vnd": sum(allocated_by_order.values()),
            "allocated_by_order": dict(sorted(allocated_by_order.items())),
            "status_by_order": dict(sorted(status_by_order.items())),
            "review_cases_created": sorted(review_cases_created),
            "evidence_ids": sorted(evidence_ids),
        }


__all__ = [
    "RunNotFoundOrOutOfScopeError",
    "SimulationDiffService",
    "SimulationTraceAdapter",
]
