"""Eligible payment-order edges and their amount bounds.

A link exists only for a pair backed by allocatable, unrevoked evidence on a
confirmed payment in the same branch and currency. Its bound is the smallest of
the evidence total, the payment amount and the order amount; what is still
allocatable subtracts active allocations on that pair. Payment- and order-wide
caps are reported separately for the verifier and EPCR, never folded silently.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from dataguard.core.evidence import EligibleLink, Evidence, EvidenceEligibility
from dataguard.reconciliation.matcher import OrderFact, PaymentFact

ALLOCATABLE = frozenset(
    {EvidenceEligibility.VERIFIED_FOR_ALLOCATION, EvidenceEligibility.CONFIRMED_MANUAL}
)


@dataclass(frozen=True, slots=True)
class Allocation:
    payment_id: str
    order_id: str
    amount_vnd: int
    status: str = "Active"


@dataclass(frozen=True)
class Eligibility:
    links: tuple[EligibleLink, ...]
    over_allocated: tuple[tuple[str, str], ...]  # pairs whose active total exceeds the bound
    payment_remaining_vnd: dict[str, int]
    order_remaining_vnd: dict[str, int]


def _active(allocations: Iterable[Allocation]) -> list[Allocation]:
    return [a for a in allocations if a.status == "Active"]


def compute_eligibility(
    evidence: Iterable[Evidence],
    payments: Iterable[PaymentFact],
    orders: Iterable[OrderFact],
    allocations: Iterable[Allocation] = (),
) -> Eligibility:
    payment_by_id = {p.payment_id: p for p in payments}
    order_by_id = {o.order_id: o for o in orders}
    active = _active(allocations)
    per_pair: dict[tuple[str, str], int] = defaultdict(int)
    per_payment: dict[str, int] = defaultdict(int)
    per_order: dict[str, int] = defaultdict(int)
    for a in active:
        per_pair[(a.payment_id, a.order_id)] += a.amount_vnd
        per_payment[a.payment_id] += a.amount_vnd
        per_order[a.order_id] += a.amount_vnd

    grouped: dict[tuple[str, str], list[Evidence]] = defaultdict(list)
    for e in evidence:
        if (
            e.eligibility in ALLOCATABLE
            and not e.capability.revoked
            and "allocation" in e.capability.allowed_uses
            and e.payment_id
            and e.order_id
            and e.amount_bound_vnd is not None
        ):
            grouped[(e.payment_id, e.order_id)].append(e)

    links, over = [], []
    for (payment_id, order_id), items in sorted(grouped.items()):
        payment, order = payment_by_id.get(payment_id), order_by_id.get(order_id)
        if (
            payment is None
            or order is None
            or payment.effective_status != "Confirmed"
            or payment.branch_scope != order.branch_id
            or payment.currency != "VND"
            or order.currency != "VND"
            or not all(set(e.branch_scope) == {order.branch_id} for e in items)
        ):
            continue
        bound = min(
            sum(e.amount_bound_vnd or 0 for e in items), payment.amount_vnd, order.amount_vnd
        )
        used = per_pair[(payment_id, order_id)]
        if used > bound:
            over.append((payment_id, order_id))
            continue
        links.append(
            EligibleLink(
                payment_id=payment_id,
                order_id=order_id,
                branch_id=order.branch_id,
                evidence_ids=sorted(e.evidence_id for e in items),
                max_amount_vnd=bound,
                existing_allocated_vnd=used,
                remaining_bound_vnd=bound - used,
                evidence_version=max(e.evidence_version for e in items),
            )
        )
    return Eligibility(
        tuple(links),
        tuple(over),
        {
            p.payment_id: max(0, p.amount_vnd - per_payment[p.payment_id])
            if p.effective_status == "Confirmed"
            else 0
            for p in payment_by_id.values()
        },
        {o.order_id: max(0, o.amount_vnd - per_order[o.order_id]) for o in order_by_id.values()},
    )
