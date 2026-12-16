"""Reconciliation cases with structured evidence references.

Cases are detection output with deterministic IDs, exposed through reads and the
run API. They are not `review_cases` rows: creating those is a typed write action
that goes through policy, simulation and approval.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from dataguard.core.base import sha256_canonical
from dataguard.core.execution import DiscrepancyCaseSummary

from .discrepancy import Discrepancy, detect_discrepancies
from .matcher import Match, MatchResult, OrderFact, PaymentFact, SettlementFact, match_records

EvidenceLookup = Callable[[Match], Iterable[str]]


@dataclass(frozen=True, slots=True)
class ReconciliationCase:
    case_id: str
    idempotency_key: str
    tenant_id: str
    discrepancy: Discrepancy
    evidence_ids: tuple[str, ...] = ()
    status: str = "Open"

    def summary(self) -> DiscrepancyCaseSummary:
        d = self.discrepancy
        return DiscrepancyCaseSummary(
            case_id=self.case_id,
            branch_id=d.branch_id,
            discrepancy_type=d.kind.value,
            order_id=d.order_id,
            payment_id=d.payment_id,
            amount_vnd=d.amount_vnd,
            evidence_ids=list(self.evidence_ids),
            status=self.status,
        )


@dataclass(frozen=True)
class ReconciliationOutcome:
    matches: MatchResult
    cases: tuple[ReconciliationCase, ...]


def case_key(tenant_id: str, d: Discrepancy) -> str:
    """Same finding on the same records gives the same key on every run."""
    return sha256_canonical(
        [
            tenant_id,
            d.kind.value,
            d.reason_code,
            d.branch_id,
            d.order_id,
            d.payment_id,
            sorted(d.source_record_ids),
        ]
    )


def build_cases(
    tenant_id: str,
    discrepancies: Iterable[Discrepancy],
    evidence_for: EvidenceLookup | None = None,
) -> tuple[ReconciliationCase, ...]:
    cases: dict[str, ReconciliationCase] = {}
    for d in discrepancies:
        key = case_key(tenant_id, d)
        ids = sorted({e for m in d.matches for e in evidence_for(m)}) if evidence_for else []
        cases.setdefault(key, ReconciliationCase(f"CASE-{key[:16]}", key, tenant_id, d, tuple(ids)))
    return tuple(sorted(cases.values(), key=lambda c: c.case_id))


def reconcile(
    tenant_id: str,
    orders: Iterable[OrderFact],
    payments: Iterable[PaymentFact],
    settlements: Iterable[SettlementFact] = (),
    *,
    evidence_for: EvidenceLookup | None = None,
) -> ReconciliationOutcome:
    """Match, classify and build cases for facts already inside one task scope."""
    orders, payments = list(orders), list(payments)
    result = match_records(orders, payments, settlements)
    found = detect_discrepancies(orders, payments, result)
    return ReconciliationOutcome(result, build_cases(tenant_id, found, evidence_for))
