"""Cases, evidence, and match confirmation endpoints (BE1: S2 BE-05 & S3 BE-09)."""

from __future__ import annotations

import json
from contextlib import closing

from fastapi import APIRouter, Depends, Header, HTTPException

from dataguard.api.deps import get_settings, require_principal
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.inspection import RunView, run_view
from dataguard.api.schemas import (
    CaseCandidatesResponse,
    ConfirmMatchRequest,
    ConfirmMatchResponse,
    MatchCandidateItem,
    RunCasesResponse,
    RunEvidenceResponse,
)
from dataguard.core.base import sha256_canonical, utc_now
from dataguard.core.evidence import (
    EvidenceEligibility,
    EvidenceRelation,
    ProvenanceEdgeType,
    ProvenanceNodeType,
    SourceLocator,
)
from dataguard.core.policy_model import Principal, TaskScope
from dataguard.core.settings import AppSettings
from dataguard.data_engine.read_service import SqliteReadBackend
from dataguard.db.connection import get_connection

router = APIRouter(prefix="/runs", tags=["cases-evidence"])


@router.get(
    "/{run_id}/cases",
    response_model=RunCasesResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="List scoped discrepancy cases and evidence references for a run",
)
def get_run_cases(view: RunView = Depends(run_view)) -> RunCasesResponse:
    enriched = [
        c.model_copy(update={"order_ids": c.order_ids or ([c.order_id] if c.order_id else [])})
        for c in view.run.cases
    ]
    return RunCasesResponse(run_id=view.run.run_id, cases=enriched)


@router.get(
    "/{run_id}/cases/{case_id}/candidates",
    response_model=CaseCandidatesResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="List candidate order matches for a discrepancy case with optimistic lock version",
)
def get_case_candidates(
    case_id: str,
    view: RunView = Depends(run_view),
    principal: Principal = Depends(require_principal),
    settings: AppSettings = Depends(get_settings),
) -> CaseCandidatesResponse:
    case = next((c for c in view.run.cases if c.case_id == case_id), None)
    if case is None:
        raise HTTPException(404, "Case not found.")

    order_ids = (
        list(case.order_ids) if case.order_ids else ([case.order_id] if case.order_id else [])
    )
    if case.discrepancy_type == "AMBIGUOUS_MATCH" and case.amount_vnd > 0:
        for oid, amt in view.snapshot.get("orders", {}).items():
            if int(amt) == case.amount_vnd and oid not in order_ids:
                order_ids.append(oid)

    candidates: list[MatchCandidateItem] = []
    with closing(get_connection(settings.resolved_db_path, read_only=True)) as db:
        for oid in order_ids:
            row = db.execute(
                "SELECT order_id, branch_id, amount_vnd, row_version FROM orders "
                "WHERE order_id = ? AND tenant_id = ?",
                (oid, principal.tenant_id),
            ).fetchone()
            if row is None or str(row["branch_id"]) not in set(principal.branch_ids):
                continue
            candidates.append(
                MatchCandidateItem(
                    candidate_id=f"{case_id}:{oid}",
                    order_id=oid,
                    payment_id=case.payment_id,
                    amount_vnd=int(row["amount_vnd"]),
                    reason=(
                        f"Trùng số tiền {int(row['amount_vnd']):,} ₫ với thanh toán "
                        f"{case.payment_id or 'chờ đối chiếu'} ({case.discrepancy_type})."
                    ),
                    version=int(row["row_version"]),
                )
            )
    expected_version = max((c.version for c in candidates), default=1)
    return CaseCandidatesResponse(
        run_id=view.run.run_id,
        case_id=case_id,
        amount_vnd=case.amount_vnd,
        expected_version=expected_version,
        candidates=candidates,
    )


@router.get(
    "/{run_id}/evidence/{evidence_id}",
    response_model=RunEvidenceResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Inspect scoped evidence record, source locator, claim, and eligibility",
)
def get_run_evidence(
    evidence_id: str,
    view: RunView = Depends(run_view),
    principal: Principal = Depends(require_principal),
    settings: AppSettings = Depends(get_settings),
) -> RunEvidenceResponse:
    if evidence_id not in view.snapshot.get("evidence", []):
        raise HTTPException(404, "Evidence not found.")
    scope = TaskScope.model_validate(view.snapshot["scope"])
    with closing(get_connection(settings.resolved_db_path, read_only=True)) as db:
        ev = SqliteReadBackend().get_evidence(db, principal, scope, evidence_id)
    if not ev:
        raise HTTPException(404, "Evidence not found.")

    used_steps: list[int] = []
    rev = view.revisions.get(view.run.revision)
    if rev is not None:
        for idx, action in enumerate(rev.plan.topological_order(), 1):
            if evidence_id in action.evidence_ids:
                used_steps.append(idx)
    ev = ev.model_copy(
        update={
            "import_id": ev.import_id or ev.source_locator.source_id,
            "used_in_steps": used_steps,
        }
    )
    return RunEvidenceResponse(run_id=view.run.run_id, evidence=ev)


@router.post(
    "/{run_id}/matches/confirm",
    response_model=ConfirmMatchResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Confirm or reject an existing ambiguous match candidate (expected_version checked)",
)
def confirm_run_match(
    payload: ConfirmMatchRequest,
    view: RunView = Depends(run_view),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(require_principal),
    settings: AppSettings = Depends(get_settings),
) -> ConfirmMatchResponse:
    if not payload.reason.strip():
        raise HTTPException(422, "Reason is required when confirming or rejecting a match.")

    # Parse candidate_id ("<case_id>:<order_id>" or bare "<order_id>")
    if ":" in payload.candidate_id:
        case_id, order_id = payload.candidate_id.split(":", 1)
    else:
        case_id, order_id = None, payload.candidate_id

    case = next(
        (
            c
            for c in view.run.cases
            if (case_id and c.case_id == case_id)
            or (not case_id and (c.order_id == order_id or order_id in c.order_ids))
        ),
        None,
    )
    if case is None:
        raise HTTPException(404, "Match candidate case not found in run.")

    now_iso = utc_now().isoformat()
    ev_seed = idempotency_key or f"{view.run.run_id}:{payload.candidate_id}:{payload.decision}"
    ev_id = f"EV-MAN-{sha256_canonical([principal.tenant_id, ev_seed])[:10].upper()}"

    with closing(get_connection(settings.resolved_db_path)) as db:
        order_row = db.execute(
            "SELECT order_id, branch_id, amount_vnd, row_version FROM orders "
            "WHERE order_id = ? AND tenant_id = ?",
            (order_id, principal.tenant_id),
        ).fetchone()
        if order_row is None or str(order_row["branch_id"]) not in set(principal.branch_ids):
            raise HTTPException(404, "Candidate order not found in scope.")

        if idempotency_key:
            existing_ev = db.execute(
                "SELECT evidence_id FROM evidence WHERE evidence_id = ? AND tenant_id = ?",
                (ev_id, principal.tenant_id),
            ).fetchone()
            if existing_ev is not None:
                return ConfirmMatchResponse(
                    run_id=view.run.run_id,
                    candidate_id=payload.candidate_id,
                    decision=payload.decision,
                    evidence_id=str(existing_ev["evidence_id"]),
                    new_run_id=None,
                )

        actual_version = int(order_row["row_version"])
        if actual_version != payload.expected_version:
            raise HTTPException(
                409,
                f"Candidate version mismatch: expected {payload.expected_version}, "
                f"current {actual_version}.",
            )

        with db:
            if payload.decision == "reject":
                db.execute(
                    "UPDATE review_cases SET status = 'Deferred' "
                    "WHERE case_id = ? AND tenant_id = ?",
                    (case.case_id, principal.tenant_id),
                )
                return ConfirmMatchResponse(
                    run_id=view.run.run_id,
                    candidate_id=payload.candidate_id,
                    decision="reject",
                    evidence_id=None,
                    new_run_id=None,
                )

            # Confirm match: anchor manual evidence to an existing immutable source_record in scope
            sr_row = db.execute(
                "SELECT source_record_id, import_id, source_hash FROM source_records "
                "WHERE tenant_id = ? ORDER BY created_at DESC LIMIT 1",
                (principal.tenant_id,),
            ).fetchone()
            if sr_row is None:
                raise HTTPException(
                    409, "No source record available to anchor manual confirmation."
                )

            locator = SourceLocator(
                source_id=str(sr_row["import_id"]),
                source_type="csv",
                source_hash=str(sr_row["source_hash"]),
                record_pk=order_id,
            )
            db.execute(
                """
                INSERT OR IGNORE INTO evidence (
                    evidence_id, tenant_id, branch_scope_json, relation, claim,
                    source_id, source_record_id, source_hash, locator_json,
                    payment_id, order_id, amount_bound_vnd, classification,
                    allowed_uses_json, eligibility, evidence_version, revoked, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'financial_data', ?, ?, 1, 0, ?)
                """,
                (
                    ev_id,
                    principal.tenant_id,
                    json.dumps([str(order_row["branch_id"])]),
                    EvidenceRelation.MANUAL_CONFIRMATION.value,
                    f"Xác nhận thủ công bởi {principal.user_id}: {payload.reason.strip()}",
                    str(sr_row["import_id"]),
                    str(sr_row["source_record_id"]),
                    str(sr_row["source_hash"]),
                    locator.model_dump_json(),
                    case.payment_id,
                    order_id,
                    int(order_row["amount_vnd"]),
                    json.dumps(["allocation", "reconciliation", "status_update"]),
                    EvidenceEligibility.CONFIRMED_MANUAL.value,
                    now_iso,
                ),
            )
            db.execute(
                """
                INSERT OR IGNORE INTO evidence_edges (
                    edge_id, tenant_id, edge_type, from_node_type, from_node_id,
                    to_node_type, to_node_id, version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    f"ED-MAT-{order_id}-{ev_id}",
                    principal.tenant_id,
                    ProvenanceEdgeType.MATCHED_BY.value,
                    ProvenanceNodeType.CANONICAL_ENTITY.value,
                    order_id,
                    ProvenanceNodeType.EVIDENCE.value,
                    ev_id,
                    now_iso,
                ),
            )
            db.execute(
                "UPDATE orders SET row_version = row_version + 1, updated_at = ? "
                "WHERE order_id = ? AND tenant_id = ?",
                (now_iso, order_id, principal.tenant_id),
            )
            db.execute(
                "UPDATE review_cases SET status = 'Resolved' "
                "WHERE case_id = ? AND tenant_id = ?",
                (case.case_id, principal.tenant_id),
            )

    return ConfirmMatchResponse(
        run_id=view.run.run_id,
        candidate_id=payload.candidate_id,
        decision="confirm",
        evidence_id=ev_id,
        new_run_id=None,
    )
