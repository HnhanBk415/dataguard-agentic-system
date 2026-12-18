"""Scoped projections of persisted inputs, decisions and receipts. Never re-run the planner."""

import json
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException

from dataguard.api.deps import get_settings, require_principal
from dataguard.api.schemas import RunDetailResponse
from dataguard.core.execution import RunOutcome
from dataguard.core.plan import Plan
from dataguard.core.policy_model import PolicyDecision, Principal
from dataguard.core.settings import AppSettings
from dataguard.core.simulation import SimulationResult
from dataguard.db.connection import get_connection
from dataguard.harness.sqlite_store import SqliteRunStore
from dataguard.harness.store import RunRecord, RunStoreError
from dataguard.simulation.adapters import RunNotFoundOrOutOfScopeError, load_scoped_run_outcome


def allocated(run: RunOutcome) -> int:
    changes = run.receipt.committed_diff if run.receipt else run.diff
    return sum(
        (c.after or {}).get("amount_vnd", 0)
        for c in changes
        if c.table == "payment_allocations"
        and c.op == "INSERT"
        and (c.after or {}).get("status") == "Active"
    )


@dataclass
class Revision:
    plan: Plan
    decision: PolicyDecision
    simulation: SimulationResult | None

    def summary(self):
        return dict(
            revision=self.plan.revision,
            source=self.plan.source,
            valid=bool(self.simulation and self.simulation.verified),
        )


@dataclass
class RunView:
    record: RunRecord
    payload: dict
    snapshot: dict
    revisions: dict[int, Revision]
    approval: dict | None

    @property
    def run(self):
        return self.record.outcome

    def detail(self):
        run = self.run
        rev = self.revisions.get(run.revision)
        simulation = rev.simulation if rev else None
        end = self.payload.get("date_end_exclusive")
        return RunDetailResponse(
            **run.model_dump(),
            created_by=self.record.requester_id,
            created_at=self.record.created_at,
            branch_ids=self.record.branch_ids,
            original_query=self.payload.get("query"),
            approval=self.approval,
            allocated_vnd=allocated(run),
            unresolved_vnd=self.residual if self.snapshot else None,
            date_start=(self.payload.get("date_start") or "")[:10] or None,
            date_end=(datetime.fromisoformat(end) - timedelta(microseconds=1)).date().isoformat()
            if end
            else None,
            data_version=simulation.data_version if simulation else None,
            policy_version=rev.decision.policy_version if rev else None,
            clarifications=[c for t in run.trace for c in t.payload.get("clarifications", [])],
        )

    @property
    def residual(self):
        return max(
            0,
            sum(self.snapshot.get("orders", {}).values())
            - self.snapshot.get("baseline_allocated", 0)
            - allocated(self.run),
        )


def run_view(
    run_id: str,
    principal: Principal = Depends(require_principal),
    settings: AppSettings = Depends(get_settings),
) -> RunView:
    try:
        record = SqliteRunStore(settings.resolved_db_path).get_scoped(principal, run_id)
    except (RunStoreError, FileNotFoundError) as exc:
        raise HTTPException(404, "Run not found.") from exc
    with closing(get_connection(settings.resolved_db_path, read_only=True)) as db:
        try:
            record.outcome = load_scoped_run_outcome(db, principal, run_id)
        except RunNotFoundOrOutOfScopeError as exc:
            raise HTTPException(404, "Run not found.") from exc
        row = db.execute("SELECT * FROM run_inputs WHERE run_id=?", (run_id,)).fetchone()
        revisions = {
            r["revision"]: Revision(
                Plan.model_validate_json(r["plan_json"]),
                PolicyDecision.model_validate_json(r["decision_json"]),
                SimulationResult.model_validate_json(r["simulation_json"])
                if r["simulation_json"]
                else None,
            )
            for r in db.execute(
                "SELECT * FROM run_revisions WHERE run_id=? ORDER BY revision", (run_id,)
            )
        }
        approved = db.execute(
            """SELECT approver_id, decided_at, expires_at
            FROM approval_decisions JOIN approval_packages USING(package_hash)
            WHERE package_hash=? AND approved=1""",
            (record.outcome.package_hash,),
        ).fetchone()
    return RunView(
        record,
        json.loads(row["request_json"]) if row else {},
        json.loads(row["snapshot_json"]) if row else {},
        revisions,
        dict(approved) if approved else None,
    )
