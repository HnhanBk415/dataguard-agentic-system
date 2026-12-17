"""Registry of evidence produced during reconciliation.

Each payment-order relation from the matcher becomes one server-issued Evidence
record tied to the exact source row that supports it. Only settlement lines and
exact order codes on a confirmed payment are VERIFIED_FOR_ALLOCATION; amount/date
candidates are REVIEW_ONLY; reversals and duplicate rows are recorded but never
allocatable. Claims are structured text built here, never copied from notes.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime

from dataguard.core.base import canonical_json, utc_now
from dataguard.core.evidence import Evidence, EvidenceEligibility, EvidenceRelation, SourceLocator
from dataguard.core.policy_model import Capability
from dataguard.reconciliation.cases import EvidenceLookup
from dataguard.reconciliation.matcher import Match, MatchKind, MatchResult, PaymentFact

ALLOCATION_USES = ("reconciliation", "allocation")
REVIEW_USES = ("reconciliation", "review")
AUDIT_USES = ("reconciliation", "audit")
_RELATION = {
    MatchKind.SETTLEMENT_1_TO_N: EvidenceRelation.SETTLEMENT_1_TO_N,
    MatchKind.EXACT_ORDER_REF: EvidenceRelation.EXACT_ORDER_REF,
    MatchKind.AMOUNT_DATE_CANDIDATE: EvidenceRelation.AMOUNT_DATE_HEURISTIC,
}
_IDENTITY = (
    "tenant_id",
    "relation",
    "source_record_id",
    "payment_id",
    "order_id",
    "amount_bound_vnd",
    "eligibility",
    "branch_scope_json",
)


class EvidenceConflict(ValueError):
    """An evidence ID already exists with different facts; evidence is never rewritten."""


def _claim(match: Match) -> str:
    if match.kind is MatchKind.SETTLEMENT_1_TO_N:
        return (
            f"Settlement line {match.settlement_ref} allocates {match.amount_vnd} VND "
            f"of payment {match.payment_id} to order {match.order_id}"
        )
    if match.kind is MatchKind.EXACT_ORDER_REF:
        return (
            f"Payment {match.payment_id} reference names order {match.order_id} exactly; "
            f"supports up to {match.amount_vnd} VND"
        )
    return (
        f"Payment {match.payment_id} and order {match.order_id} share amount, branch and "
        "time window only; review required"
    )


def _make(
    evidence_id: str,
    tenant_id: str,
    branch: str,
    relation: EvidenceRelation,
    claim: str,
    record: str,
    locators: Mapping[str, SourceLocator],
    eligibility: EvidenceEligibility,
    uses: tuple[str, ...],
    created_at: datetime,
    *,
    payment_id: str | None,
    order_id: str | None = None,
    bound: int | None = None,
) -> Evidence:
    if record not in locators:
        raise ValueError("evidence needs a located source record")  # no provenance, no evidence
    allocatable = eligibility is EvidenceEligibility.VERIFIED_FOR_ALLOCATION
    return Evidence(
        evidence_id=evidence_id,
        tenant_id=tenant_id,
        branch_scope=[branch],
        relation=relation,
        claim=claim,
        source_locator=locators[record],
        source_record_id=record,
        canonical_entity_ids=[x for x in (payment_id, order_id) if x],
        payment_id=payment_id,
        order_id=order_id,
        amount_bound_vnd=bound,
        eligibility=eligibility,
        capability=Capability(
            tenant_id=tenant_id,
            branch_scope=[branch],
            allowed_uses=list(uses),
            amount_bound_vnd=bound,
            trusted=allocatable,
        ),
        created_at=created_at,
    )


def build_evidence(
    tenant_id: str,
    result: MatchResult,
    payments: Iterable[PaymentFact],
    locators: Mapping[str, SourceLocator],
    *,
    created_at: datetime | None = None,
) -> tuple[Evidence, ...]:
    """Deterministic: the same facts give the same evidence IDs and contents."""
    at = created_at or utc_now()
    payment_by_id = {p.payment_id: p for p in payments}
    out: list[Evidence] = []
    seen: dict[str, int] = defaultdict(int)
    relations = sorted(
        (*result.matches, *result.candidates),
        key=lambda m: (m.kind.value, m.payment_id, m.order_id, m.settlement_ref or ""),
    )
    for m in relations:
        payment = payment_by_id[m.payment_id]
        if not m.source_record_ids:
            raise ValueError("evidence needs a located source record")
        if m.kind is MatchKind.AMOUNT_DATE_CANDIDATE:
            base, status, uses = f"EVC-{m.payment_id}-{m.order_id}", "REVIEW_ONLY", REVIEW_USES
        elif payment.effective_status == "Confirmed":
            base, status, uses = (
                f"EV-{m.payment_id}-{m.order_id}",
                "VERIFIED_FOR_ALLOCATION",
                (ALLOCATION_USES),
            )
        else:
            base, status, uses = f"EVX-{m.payment_id}-{m.order_id}", "INELIGIBLE", REVIEW_USES
        seen[base] += 1
        evidence_id = base if seen[base] == 1 else f"{base}-{seen[base]}"
        out.append(
            _make(
                evidence_id,
                tenant_id,
                m.branch_id,
                _RELATION[m.kind],
                _claim(m),
                m.source_record_ids[0],
                locators,
                EvidenceEligibility(status),
                uses,
                at,
                payment_id=m.payment_id,
                order_id=m.order_id,
                bound=m.amount_vnd,
            )
        )
    for p in sorted(payment_by_id.values(), key=lambda p: p.payment_id):
        if not p.source_record_ids:
            continue
        if len(p.source_record_ids) > 1:
            claim = f"{len(p.source_record_ids)} source rows represent one payment {p.payment_id}"
            out.append(
                _make(
                    f"EVD-{p.payment_id}",
                    tenant_id,
                    p.branch_scope,
                    EvidenceRelation.SOURCE_DUPLICATE,
                    claim,
                    p.source_record_ids[-1],
                    locators,
                    EvidenceEligibility.INELIGIBLE,
                    AUDIT_USES,
                    at,
                    payment_id=p.payment_id,
                )
            )
        if p.effective_status == "Reversed":
            claim = f"Payment {p.payment_id} is reversed; nothing may be allocated from it"
            out.append(
                _make(
                    f"EVR-{p.payment_id}",
                    tenant_id,
                    p.branch_scope,
                    EvidenceRelation.REVERSAL,
                    claim,
                    p.source_record_ids[0],
                    locators,
                    EvidenceEligibility.INELIGIBLE,
                    REVIEW_USES,
                    at,
                    payment_id=p.payment_id,
                    bound=0,
                )
            )
    return tuple(out)


def evidence_lookup(evidence: Iterable[Evidence]) -> EvidenceLookup:
    """Match -> evidence IDs for the same pair, to attach to reconciliation cases."""
    index: dict[tuple[str | None, str | None, str], list[str]] = defaultdict(list)
    for e in evidence:
        index[(e.payment_id, e.order_id, e.source_record_id)].append(e.evidence_id)

    def lookup(match: Match) -> list[str]:
        return [
            evidence_id
            for record in match.source_record_ids[:1]
            for evidence_id in index.get((match.payment_id, match.order_id, record), [])
        ]

    return lookup


def _row(e: Evidence) -> dict[str, object]:
    return {
        "evidence_id": e.evidence_id,
        "tenant_id": e.tenant_id,
        "branch_scope_json": json.dumps(e.branch_scope),
        "relation": e.relation.value,
        "claim": e.claim,
        "source_id": e.source_locator.source_id,
        "source_record_id": e.source_record_id,
        "source_hash": e.source_locator.source_hash,
        "locator_json": canonical_json(e.source_locator.model_dump(exclude_none=True)),
        "payment_id": e.payment_id,
        "order_id": e.order_id,
        "amount_bound_vnd": e.amount_bound_vnd,
        "classification": e.capability.classification,
        "allowed_uses_json": json.dumps(e.capability.allowed_uses),
        "eligibility": e.eligibility.value,
        "evidence_version": e.evidence_version,
        "revoked": int(e.capability.revoked),
        "created_at": e.created_at.isoformat(),
    }


def record_evidence(conn: sqlite3.Connection, evidence: Iterable[Evidence]) -> int:
    """Append inside the caller's transaction; an existing ID must carry the same facts."""
    if not conn.in_transaction:
        raise RuntimeError("record_evidence requires the caller's write transaction")
    inserted = 0
    for e in evidence:
        row = _row(e)
        existing = conn.execute(
            "SELECT * FROM evidence WHERE evidence_id = ?", (e.evidence_id,)
        ).fetchone()
        if existing is not None:
            if any(existing[k] != row[k] for k in _IDENTITY if k != "branch_scope_json") or (
                json.loads(existing["branch_scope_json"]) != e.branch_scope
            ):
                raise EvidenceConflict(f"evidence {e.evidence_id} differs from the stored record")
            continue
        conn.execute(
            f"INSERT INTO evidence ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
            tuple(row.values()),
        )
        inserted += 1
    return inserted
