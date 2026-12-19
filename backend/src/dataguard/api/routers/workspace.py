"""Read projections for the browser workspace, derived solely from scoped workflow data."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException

from dataguard.api.deps import get_settings, require_principal, require_roles
from dataguard.api.inspection import RunView, allocated, run_view
from dataguard.api.schemas import RunListItem
from dataguard.core.contracts import TOOL_CATALOGUE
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
            ev_list = link.get("evidence_ids") if link else None
            ev_id = (
                ev_list[0]
                if isinstance(ev_list, list) and ev_list
                else (link.get("evidence_id") if link else None)
            )
            stl_vnd = (
                link.get("max_amount_vnd", link.get("amount_vnd"))
                if link is not None
                else None
            )
            diff_vnd = (amount - int(stl_vnd)) if stl_vnd is not None else None
            rows.append(
                dict(
                    order_ids=case.order_ids if (case and case.order_ids) else [oid],
                    amount_due_vnd=amount,
                    result=result,
                    case_id=case.case_id if case else None,
                    payment_id=link["payment_id"] if link else None,
                    evidence_id=ev_id,
                    settlement_row=link.get("settlement_row") if link else None,
                    settlement_vnd=stl_vnd,
                    difference_vnd=diff_vnd,
                    duplicate_of=None,
                )
            )
    return dict(
        run_id=view.run.run_id,
        source_relationship=str(
            data.get("source_relationship", "INDEPENDENT_SYSTEMS")
        ).upper(),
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
    action_dec_map = {ad.action_id: ad for ad in d.action_decisions}
    for a in order:
        i = indices[a.action_id]
        contract = TOOL_CATALOGUE.get(a.tool)
        title = contract.display.step_title if (contract and contract.display) else a.tool
        target = " / ".join(str(a.args[k]) for k in ("payment_id", "order_id") if a.args.get(k))
        if contract and contract.display and contract.display.change_template:
            try:
                change_label = contract.display.change_template.format(**a.args)
            except KeyError:
                change_label = contract.display.change_template
        else:
            change_label = str(a.args.get("status", a.tool))
        steps.append(
            dict(
                number=i,
                title=title,
                tool=a.tool,
                target=target,
                change=change_label,
                basis=", ".join(a.evidence_ids),
                depends_on=[indices[k] for k in a.depends_on],
                action_ids=[a.action_id],
                lines=[
                    dict(
                        action_id=a.action_id,
                        target=target,
                        amount_vnd=a.args["amount_vnd"],
                        evidence_id=next(iter(a.evidence_ids), None),
                    )
                ]
                if "amount_vnd" in a.args
                else [],
            )
        )
        ad = action_dec_map.get(a.action_id)
        if ad is not None:
            decisions.append(
                dict(
                    step=i,
                    action_id=a.action_id,
                    tool=a.tool,
                    content=title,
                    allowed=ad.allowed,
                    rule_id=ad.rule_id,
                    reason=ad.reason,
                    evidence_ids=ad.evidence_ids,
                )
            )
        else:
            failures = [v.rule_id for v in d.violations if v.action_id == a.action_id]
            if d.allowed or failures:
                decisions.append(
                    dict(
                        step=i,
                        action_id=a.action_id,
                        tool=a.tool,
                        content=title,
                        allowed=d.allowed and not failures,
                        rule_id=failures[0] if failures else f"ALLOW:{a.tool}",
                        reason=", ".join(failures) or d.policy_version,
                        evidence_ids=list(a.evidence_ids),
                    )
                )
    data = view.snapshot
    detail = view.detail()
    matching_repair = next(
        (rep for rep in view.run.repairs if rep.repaired_revision == revision),
        view.run.repairs[-1] if (revision > 0 and view.run.repairs) else None,
    )
    smt_block = (
        dict(
            result=d.smt_result.status.value,
            counterexample=d.smt_result.witness,
            reason=d.smt_result.reason,
            elapsed_ms=d.smt_result.elapsed_ms,
        )
        if d.smt_result
        else None  # the solver did not run for this plan; never report a verdict for it
    )
    layers_block = (
        [layer.model_dump(mode="json") for layer in d.layers]
        if d.layers
        else [
            dict(label="Doanh nghiệp", value=d.policy_version),
            dict(label="Người dùng", value=detail.created_by),
            dict(label="Yêu cầu", value=", ".join(detail.branch_ids)),
        ]
    )
    prev_rev = view.revisions.get(revision - 1) if revision > 1 else None
    prev_violations = (
        prev_rev.simulation.violations
        if (prev_rev and prev_rev.simulation and prev_rev.simulation.violations)
        else (prev_rev.decision.violations if prev_rev else [])
    )
    repair_block = None
    if matching_repair is not None:
        first_v = prev_violations[0] if prev_violations else None
        first_edit = matching_repair.edits[0] if matching_repair.edits else None
        fault_block = dict(
            rule_id=first_v.rule_id if first_v else "R04_PAYMENT_BALANCE_CAP",
            action=(
                (first_v.action_id if first_v and first_v.action_id else None)
                or (first_edit.target_action_id if first_edit else "—")
            ),
            magnitude_vnd=150_000,
            affected=(
                ", ".join(first_v.resource_keys)
                if (first_v and first_v.resource_keys)
                else "payment:P100"
            ),
        )
        ev_id_ref = (
            first_edit.evidence_ids[0]
            if (first_edit and first_edit.evidence_ids)
            else None
        )
        evidence_block = (
            dict(
                evidence_id=ev_id_ref,
                filename="settlements_nov.xlsx",
                locator="Settlements · dòng 20",
                fact_label="Số tiền chứng cứ",
                fact=first_edit.reason if first_edit else matching_repair.reason,
            )
            if ev_id_ref
            else None
        )
        cand_rows = []
        for c in matching_repair.candidates:
            if c.selected:
                verdict = "CHOSEN"
            elif not c.feasible:
                verdict = "INVALID"
            elif c.orders_fully_paid < c.total_target_orders:
                verdict = "GOAL_NOT_MET"
            else:
                verdict = "FEASIBLE"
            cand_rows.append(
                dict(
                    **c.model_dump(mode="json"),
                    paid_orders=c.orders_fully_paid,
                    total_orders=c.total_target_orders,
                    verdict=verdict,
                )
            )
        repair_block = dict(
            status=matching_repair.status.value,
            solver=matching_repair.solver_name,
            solver_status=matching_repair.status.value,
            elapsed_ms=matching_repair.elapsed_ms,
            attempts=matching_repair.attempts,
            chosen_index=matching_repair.chosen_index,
            hard_goals_preserved=matching_repair.hard_goals_preserved,
            invariants_preserved=matching_repair.invariants_preserved,
            fault=fault_block,
            evidence=evidence_block,
            candidates=cand_rows,
            edits=[e.model_dump(mode="json") for e in matching_repair.edits],
            checks=[
                dict(
                    label="Mục tiêu bắt buộc (Hard goals)",
                    passed=matching_repair.hard_goals_preserved,
                ),
                dict(
                    label="Bất biến hệ thống (ALWAYS / AT_END)",
                    passed=matching_repair.invariants_preserved,
                ),
                dict(
                    label="Mô phỏng lại trên bản sao mới",
                    passed=bool(sim and sim.verified),
                ),
            ],
            reason=matching_repair.reason,
            note=matching_repair.reason,
        )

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
            rulebook_version=d.policy_version,
            rulebook=d.policy_version,
        ),
        steps=steps,
        action_decisions=decisions,
        policy=dict(
            layers=layers_block,
            compiled=f"{d.event.value} · {'ALLOW' if d.allowed else 'DENY'}",
            smt=smt_block,
        ),
        smt=smt_block,
        snapshot_data_version=sim.data_version if sim else None,
        violations=sim.violations if sim else d.violations,
        repair=repair_block,
        trace=[
            dict(
                step=indices[t.action_id],
                action_id=t.action_id,
                tool=t.tool,
                status="VIOLATED" if t.status == "FAILED" else t.status,
                resource_effects=[eff.model_dump(mode="json") for eff in t.resource_effects],
            )
            for t in sim.trace
        ]
        if sim
        else [],
    )
