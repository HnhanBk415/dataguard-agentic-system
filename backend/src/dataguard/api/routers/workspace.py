"""Read projections for the browser workspace, derived solely from scoped workflow data."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException

from dataguard.api.deps import get_settings, require_principal, require_roles
from dataguard.api.inspection import RunView, allocated, run_view
from dataguard.api.schemas import RunListItem
from dataguard.core.execution import RunOutcome, RunStatus
from dataguard.core.policy_model import Principal, Role
from dataguard.core.settings import AppSettings
from dataguard.data_engine.intake import list_scoped_imports
from dataguard.db.connection import get_connection
from dataguard.harness.sqlite_store import SqliteRunStore

router = APIRouter(tags=["workspace"])


def _runs(
    principal: Principal = Depends(require_principal), settings: AppSettings = Depends(get_settings)
):
    if not settings.resolved_db_path.is_file():
        raise HTTPException(503, "Run database is not initialized.")
    rows = SqliteRunStore(settings.resolved_db_path).list_scoped(
        principal, mine=False, status=None, cursor=None, limit=-1
    )
    return [(r, RunOutcome.model_validate_json(r["outcome_json"])) for r in rows]


@router.get("/dashboard/summary")
def dashboard(
    principal: Principal = Depends(require_principal),
    settings: AppSettings = Depends(get_settings),
    rows=Depends(_runs),
):
    with closing(get_connection(settings.resolved_db_path, read_only=True)) as db:
        pending = list_scoped_imports(
            db, principal, mapping_status="pending", cursor=None, limit=-1
        )
    waiting = [r.run_id for _, r in rows if r.status == RunStatus.AWAITING_APPROVAL]
    cases = {c.case_id for _, r in rows for c in r.cases if c.status.lower() == "open"}
    return dict(
        runs_awaiting_approval=len(waiting),
        open_cases=len(cases),
        imports_pending_mapping=len(pending),
        awaiting_run_ids=waiting[:10],
        pending_import_filenames=[p["filename"] for p in pending[:10]],
    )


@router.get("/activity")
def activity(rows=Depends(_runs)):
    events = sorted((e for _, r in rows for e in r.trace), key=lambda e: e.timestamp, reverse=True)
    return dict(
        items=[
            dict(
                event_id=e.event_id,
                actor_id=e.actor_id,
                text=f"{e.run_id} · {e.event_type}",
                timestamp=e.timestamp,
            )
            for e in events[:30]
        ]
    )


@router.get("/approvals/inbox")
def inbox(principal: Principal = Depends(require_roles(Role.APPROVER)), rows=Depends(_runs)):
    items = []
    now = datetime.now(UTC)
    week = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    committed = []
    for row, r in rows:
        if row["requester_id"] == principal.user_id:
            continue
        if r.receipt and r.receipt.committed_at >= week:
            committed.append(allocated(r))
        if r.status in (RunStatus.AWAITING_APPROVAL, RunStatus.APPROVED):
            items.append(
                RunListItem(
                    run_id=r.run_id,
                    title=r.run_id,
                    status=r.status,
                    created_by=row["requester_id"],
                    created_at=row["created_at"],
                    allocated_vnd=allocated(r),
                    change_count=len(r.diff),
                )
            )
    waiting = [i.created_at for i in items if i.status == RunStatus.AWAITING_APPROVAL]
    approved = [i.run_id for i in items if i.status == RunStatus.APPROVED]
    return dict(
        items=items,
        awaiting_count=len(waiting),
        oldest_awaiting_at=min(waiting, default=None),
        approved_pending_commit_count=len(approved),
        approved_run_ids=approved,
        committed_this_week_count=len(committed),
        committed_this_week_vnd=sum(committed),
    )


@router.get("/runs/{run_id}/commit-preview")
def preview(
    view: RunView = Depends(run_view), principal: Principal = Depends(require_roles(Role.APPROVER))
):
    r = view.run
    if view.record.requester_id == principal.user_id:
        raise HTTPException(403, "Requester cannot commit.")
    version = view.detail().data_version
    if r.status != RunStatus.APPROVED or version is None or not r.package_hash:
        raise HTTPException(409, "No approved package.")
    return dict(
        change_count=len(r.diff),
        allocated_vnd=allocated(r),
        package_hash=r.package_hash,
        data_version_before=version,
        data_version_after=version + 1,
        idempotency_key=uuid4().hex,
    )


@router.get("/runs/{run_id}/reconciliation")
def reconciliation(view: RunView = Depends(run_view)):
    data = view.snapshot
    if not data:
        raise HTTPException(409, "No reconciliation snapshot.")
    rows = []
    matched = set()
    for oid, amount in data["orders"].items():
        case = next((c for c in view.run.cases if c.order_id == oid), None)
        links = [link for link in data["links"] if link["order_id"] == oid]
        covered = sum(link["max_amount_vnd"] for link in links)
        if links and covered == amount and (not case or case.discrepancy_type == "STATUS_MISMATCH"):
            matched.add(oid)
        for link in links or [None]:
            result = "MATCHED" if oid in matched else "AMOUNT_MISMATCH"
            if not link:
                result = "NEEDS_CONFIRMATION" if case and case.evidence_ids else "NO_PAYMENT"
            rows.append(
                dict(
                    order_ids=[oid],
                    amount_due_vnd=amount,
                    result=result,
                    case_id=case.case_id if case else None,
                    payment_id=link["payment_id"] if link else None,
                    evidence_id=link["evidence_ids"][0] if link else None,
                )
            )
    return dict(
        run_id=view.run.run_id,
        sources=data["sources"],
        rows=rows,
        totals=dict(
            matched=len(matched),
            cases=len(view.run.cases),
            duplicates=sum("DUPLICATE" in c.discrepancy_type for c in view.run.cases),
        ),
    )


@router.get("/runs/{run_id}/plans")
def plans(view: RunView = Depends(run_view)):
    return dict(run_id=view.run.run_id, revisions=[v.summary() for v in view.revisions.values()])


@router.get("/runs/{run_id}/plans/{revision}")
def plan_detail(revision: int, view: RunView = Depends(run_view)):
    rev = view.revisions.get(revision)
    if not rev:
        raise HTTPException(404, "Revision not found.")
    d = rev.decision
    sim = rev.simulation
    order = rev.plan.topological_order()
    indices = {a.action_id: i for i, a in enumerate(order, 1)}
    steps = []
    decisions = []
    for a in order:
        i = indices[a.action_id]
        target = " / ".join(str(a.args[k]) for k in ("payment_id", "order_id") if a.args.get(k))
        steps.append(
            dict(
                number=i,
                title=a.tool,
                target=target,
                change=str(a.args.get("status", a.tool)),
                basis=", ".join(a.evidence_ids),
                depends_on=[indices[k] for k in a.depends_on],
                action_ids=[a.action_id],
                lines=[
                    dict(
                        target=target,
                        amount_vnd=a.args["amount_vnd"],
                        evidence_id=next(iter(a.evidence_ids), None),
                    )
                ]
                if "amount_vnd" in a.args
                else [],
            )
        )
        failures = [v.rule_id for v in d.violations if v.action_id == a.action_id]
        if d.allowed or failures:
            decisions.append(
                dict(
                    step=i,
                    content=a.tool,
                    allowed=d.allowed,
                    reason=", ".join(failures) or d.policy_version,
                )
            )
    data = view.snapshot
    detail = view.detail()
    return dict(
        **rev.summary(),
        run_id=view.run.run_id,
        query=detail.original_query,
        branch_ids=detail.branch_ids,
        date_start=detail.date_start,
        date_end=detail.date_end,
        allow_partial_completion=view.payload.get("allow_partial_completion", False),
        context=dict(
            orders=len(data.get("orders", {})),
            payments=len(data.get("payments", {})),
            evidence=len(data.get("evidence", [])),
            rulebook=d.policy_version,
        ),
        steps=steps,
        action_decisions=decisions,
        policy=dict(
            layers=[dict(label="Policy", value=d.policy_version)],
            compiled=f"{d.event.value} · {'ALLOW' if d.allowed else 'DENY'}",
        ),
        snapshot_data_version=sim.data_version if sim else None,
        violations=sim.violations if sim else d.violations,
        trace=[
            dict(
                step=indices[t.action_id],
                status="VIOLATED" if t.status == "FAILED" else t.status,
                resource_effects=[],
            )
            for t in sim.trace
        ]
        if sim
        else [],
    )
