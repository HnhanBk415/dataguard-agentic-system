"""Classify matcher output into discrepancies. Pure: no database, no writes.

`review_only` marks findings that must go to a person (amount/date heuristics,
ambiguity, reversal, overflow): nothing downstream may resolve them automatically.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from .matcher import IssueKind, Match, MatchResult, OrderFact, PaymentFact

DUPLICATE_WINDOW = timedelta(minutes=10)


class DiscrepancyType(StrEnum):
    STATUS_MISMATCH = "STATUS_MISMATCH"
    PARTIAL_PAYMENT = "PARTIAL_PAYMENT"
    UNMATCHED_PAYMENT = "UNMATCHED_PAYMENT"
    POSSIBLE_DUPLICATE = "POSSIBLE_DUPLICATE"
    CONFIRMED_SOURCE_DUPLICATE = "CONFIRMED_SOURCE_DUPLICATE"
    OVERPAYMENT = "OVERPAYMENT"
    ALLOCATION_OVERFLOW = "ALLOCATION_OVERFLOW"
    REVERSED_PAYMENT = "REVERSED_PAYMENT"
    CROSS_BRANCH_MISMATCH = "CROSS_BRANCH_MISMATCH"
    REPORT_MISMATCH = "REPORT_MISMATCH"
    AMBIGUOUS_MATCH = "AMBIGUOUS_MATCH"


@dataclass(frozen=True, slots=True)
class Discrepancy:
    kind: DiscrepancyType
    reason_code: str
    branch_id: str
    amount_vnd: int
    review_only: bool
    order_id: str | None = None
    payment_id: str | None = None
    matches: tuple[Match, ...] = ()  # relations behind the finding, for evidence lookup
    source_record_ids: tuple[str, ...] = ()


_ISSUE_TYPES = {
    IssueKind.CROSS_BRANCH: DiscrepancyType.CROSS_BRANCH_MISMATCH,
    IssueKind.PAYMENT_OVERFLOW: DiscrepancyType.ALLOCATION_OVERFLOW,
    IssueKind.ORDER_OVERFLOW: DiscrepancyType.ALLOCATION_OVERFLOW,
    IssueKind.UNKNOWN_PAYMENT: DiscrepancyType.REPORT_MISMATCH,
    IssueKind.UNKNOWN_ORDER: DiscrepancyType.REPORT_MISMATCH,
    IssueKind.DUPLICATE_LINE: DiscrepancyType.REPORT_MISMATCH,
}
T = DiscrepancyType


def _for_order(order: OrderFact, kind: T, reason: str, review: bool, amount: int, rel=()):
    return Discrepancy(
        kind,
        reason,
        order.branch_id,
        amount,
        review,
        order.order_id,
        matches=tuple(rel),
        source_record_ids=order.source_record_ids,
    )


def _for_payment(p: PaymentFact, kind: T, reason: str, review: bool, amount: int, rel=()):
    return Discrepancy(
        kind,
        reason,
        p.branch_scope,
        amount,
        review,
        payment_id=p.payment_id,
        matches=tuple(rel),
        source_record_ids=p.source_record_ids,
    )


def _order_findings(
    orders: list[OrderFact], usable: dict[str, list[Match]], candidates: tuple[Match, ...]
) -> list[Discrepancy]:
    found = []
    suitors: dict[str, set[str]] = defaultdict(set)
    for c in candidates:
        suitors[c.order_id].add(c.payment_id)
    for order in orders:
        rel = usable.get(order.order_id, [])
        covered = sum(m.amount_vnd for m in rel)
        if covered > order.amount_vnd:
            found.append(
                _for_order(order, T.ALLOCATION_OVERFLOW, "ORDER_OVER_COVERED", True, covered, rel)
            )
        elif covered == order.amount_vnd and order.payment_status != "Paid":
            found.append(
                _for_order(order, T.STATUS_MISMATCH, "FULLY_COVERED_NOT_PAID", False, covered, rel)
            )
        elif 0 < covered < order.amount_vnd:
            found.append(
                _for_order(order, T.PARTIAL_PAYMENT, "COVERED_BELOW_PAYABLE", False, covered, rel)
            )
        elif order.payment_status == "Paid":
            found.append(
                _for_order(
                    order, T.STATUS_MISMATCH, "PAID_WITHOUT_COVERAGE", True, order.amount_vnd, rel
                )
            )
        if len(suitors[order.order_id]) > 1:
            rel = [c for c in candidates if c.order_id == order.order_id]
            found.append(
                _for_order(order, T.AMBIGUOUS_MATCH, "ORDER_HAS_MULTIPLE_CANDIDATES", True, 0, rel)
            )
    return found


def _payment_findings(
    payments: list[PaymentFact], result: MatchResult, flagged: set[str]
) -> list[Discrepancy]:
    matched: dict[str, list[Match]] = defaultdict(list)
    for m in result.matches:
        matched[m.payment_id].append(m)
    options: dict[str, list[Match]] = defaultdict(list)
    for c in result.candidates:
        options[c.payment_id].append(c)
    found = []
    for p in payments:
        rel = matched[p.payment_id]
        if len(p.source_record_ids) > 1:  # already one canonical payment; reported only
            found.append(
                _for_payment(p, T.CONFIRMED_SOURCE_DUPLICATE, "REPEATED_EXPORT_ROWS", False, 0)
            )
        if p.effective_status == "Reversed":
            found.append(
                _for_payment(p, T.REVERSED_PAYMENT, "PAYMENT_REVERSED", True, p.amount_vnd, rel)
            )
            continue
        if p.effective_status != "Confirmed" or p.payment_id in flagged:
            continue
        unallocated = p.amount_vnd - sum(m.amount_vnd for m in rel)
        choices = options[p.payment_id]
        if rel and unallocated > 0:
            found.append(
                _for_payment(p, T.OVERPAYMENT, "PAYMENT_EXCEEDS_MATCHES", True, unallocated, rel)
            )
        elif not rel and len(choices) > 1:
            found.append(
                _for_payment(p, T.AMBIGUOUS_MATCH, "MULTIPLE_CANDIDATES", True, 0, choices)
            )
        elif not rel:
            reason = "AMOUNT_DATE_CANDIDATE_ONLY" if choices else "NO_REFERENCE"
            found.append(_for_payment(p, T.UNMATCHED_PAYMENT, reason, True, p.amount_vnd, choices))
    return found


def _possible_duplicates(payments: list[PaymentFact]) -> list[Discrepancy]:
    live = sorted(
        (
            (datetime.fromisoformat(p.occurred_at), p)
            for p in payments
            if p.effective_status == "Confirmed"
        ),
        key=lambda item: (item[0], item[1].payment_id),
    )
    found = []
    for i, (at, p) in enumerate(live):
        twins = [
            q
            for earlier, q in live[:i]
            if (q.branch_scope, q.amount_vnd) == (p.branch_scope, p.amount_vnd)
            and q.provider_txn_id != p.provider_txn_id
            and at - earlier <= DUPLICATE_WINDOW
        ]
        if twins:
            found.append(
                Discrepancy(
                    T.POSSIBLE_DUPLICATE,
                    "SAME_AMOUNT_SHORT_WINDOW",
                    p.branch_scope,
                    p.amount_vnd,
                    True,
                    payment_id=p.payment_id,
                    source_record_ids=p.source_record_ids + twins[0].source_record_ids,
                )
            )
    return found


def detect_discrepancies(
    orders: Iterable[OrderFact], payments: Iterable[PaymentFact], result: MatchResult
) -> list[Discrepancy]:
    """Deterministic findings for one tenant scope, ordered by kind then entity."""
    order_list = sorted(orders, key=lambda o: o.order_id)
    payment_list = sorted(payments, key=lambda p: p.payment_id)
    confirmed = {p.payment_id for p in payment_list if p.effective_status == "Confirmed"}
    usable: dict[str, list[Match]] = defaultdict(list)
    for m in result.matches:
        if m.payment_id in confirmed:  # reversed money covers nothing
            usable[m.order_id].append(m)

    found = _order_findings(order_list, usable, result.candidates)
    flagged = {i.payment_id for i in result.issues if i.payment_id}
    found += _payment_findings(payment_list, result, flagged)
    found += _possible_duplicates(payment_list)
    seen = set()
    for issue in result.issues:
        key = (issue.kind, issue.settlement_ref, issue.payment_id, issue.order_id)
        if key not in seen:
            seen.add(key)
            found.append(
                Discrepancy(
                    _ISSUE_TYPES[issue.kind],
                    issue.kind.value,
                    issue.branch_id or "",
                    0,
                    True,
                    issue.order_id,
                    issue.payment_id,
                    source_record_ids=issue.source_record_ids,
                )
            )
    return sorted(
        found, key=lambda d: (d.kind.value, d.reason_code, d.order_id or "", d.payment_id or "")
    )
