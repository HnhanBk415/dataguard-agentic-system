"""Deterministic payment-to-order matching over normalized, tenant-scoped facts.

Ranking follows the spec: exact order code and trusted settlement lines produce
matches; amount/date proximity only produces review candidates. Reference notes
are untrusted text: a note can only point at an order ID that already exists,
character for character. Nothing here writes to the database.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

_TOKEN = re.compile(r"[0-9A-Za-z_]+")
CANDIDATE_WINDOW = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class OrderFact:
    order_id: str
    branch_id: str
    amount_vnd: int
    order_date: str  # timezone-aware ISO 8601
    payment_status: str = "Pending"
    source_record_ids: tuple[str, ...] = ()
    currency: str = "VND"


@dataclass(frozen=True, slots=True)
class PaymentFact:
    payment_id: str
    provider_txn_id: str
    branch_scope: str
    amount_vnd: int
    effective_status: str
    occurred_at: str  # timezone-aware ISO 8601
    reference_note: str = ""
    source_record_ids: tuple[str, ...] = ()
    currency: str = "VND"


@dataclass(frozen=True, slots=True)
class SettlementFact:
    settlement_ref: str
    provider_txn_id: str
    order_id: str
    amount_vnd: int
    branch_id: str
    source_record_id: str | None = None


class MatchKind(StrEnum):
    EXACT_ORDER_REF = "EXACT_ORDER_REF"
    SETTLEMENT_1_TO_N = "SETTLEMENT_1_TO_N"
    AMOUNT_DATE_CANDIDATE = "AMOUNT_DATE_CANDIDATE"  # review only, never allocatable


class IssueKind(StrEnum):
    UNKNOWN_PAYMENT = "UNKNOWN_PAYMENT"
    UNKNOWN_ORDER = "UNKNOWN_ORDER"
    CROSS_BRANCH = "CROSS_BRANCH"
    DUPLICATE_LINE = "DUPLICATE_LINE"
    PAYMENT_OVERFLOW = "PAYMENT_OVERFLOW"  # lines of one payment sum above its amount
    ORDER_OVERFLOW = "ORDER_OVERFLOW"  # one line above the order amount


@dataclass(frozen=True, slots=True)
class Match:
    kind: MatchKind
    payment_id: str
    order_id: str
    branch_id: str
    amount_vnd: int  # upper bound this relation supports for the pair
    source_record_ids: tuple[str, ...] = ()
    settlement_ref: str | None = None


@dataclass(frozen=True, slots=True)
class MatchIssue:
    kind: IssueKind
    branch_id: str | None
    payment_id: str | None = None
    order_id: str | None = None
    settlement_ref: str | None = None
    source_record_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class MatchResult:
    matches: tuple[Match, ...] = ()
    candidates: tuple[Match, ...] = ()
    issues: tuple[MatchIssue, ...] = ()
    by_pair: dict[tuple[str, str], tuple[Match, ...]] = field(default_factory=dict)


def _instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("timezone-aware timestamp required")
    return parsed


def _records(value: str | None) -> tuple[str, ...]:
    return (value,) if value else ()


def order_fact(values: Mapping[str, str | int], records: tuple[str, ...] = ()) -> OrderFact:
    """Build from `normalize_row(..., "orders", ...)` output."""
    return OrderFact(
        str(values["order_id"]),
        str(values["branch_id"]),
        int(values["amount_vnd"]),
        str(values["order_date"]),
        str(values["payment_status"]),
        records,
        currency=str(values["currency"]),
    )


def payment_fact(
    payment_id: str,
    values: Mapping[str, str | int],
    records: tuple[str, ...] = (),
    *,
    reference_note: str = "",
) -> PaymentFact:
    """Build from a deduplicated payment; the note is raw, untrusted text."""
    return PaymentFact(
        payment_id,
        str(values["provider_txn_id"]),
        str(values["branch_scope"]),
        int(values["amount_vnd"]),
        str(values["effective_status"]),
        str(values["occurred_at"]),
        reference_note,
        records,
        currency=str(values["currency"]),
    )


def settlement_fact(values: Mapping[str, str | int], record: str | None = None) -> SettlementFact:
    return SettlementFact(
        str(values["settlement_ref"]),
        str(values["provider_txn_id"]),
        str(values["order_id"]),
        int(values["amount_vnd"]),
        str(values["branch_id"]),
        record,
    )


def referenced_order_ids(note: str, known_order_ids: Iterable[str]) -> tuple[str, ...]:
    """Order IDs a note names exactly. Ranges such as A101-A103 are not expanded."""
    known = set(known_order_ids)
    return tuple(dict.fromkeys(t for t in _TOKEN.findall(note or "") if t in known))


def _line_issue(
    line: SettlementFact, found: list[PaymentFact], order: OrderFact | None, repeats: int
) -> IssueKind | None:
    if repeats > 1:
        return IssueKind.DUPLICATE_LINE
    if len(found) != 1:
        return IssueKind.UNKNOWN_PAYMENT
    if order is None:
        return IssueKind.UNKNOWN_ORDER
    if not line.branch_id == order.branch_id == found[0].branch_scope:
        return IssueKind.CROSS_BRANCH
    if line.amount_vnd > order.amount_vnd:
        return IssueKind.ORDER_OVERFLOW
    return None


def _settlement_matches(
    settlements: Iterable[SettlementFact],
    payments: dict[str, list[PaymentFact]],
    orders: dict[str, OrderFact],
) -> tuple[list[Match], list[MatchIssue]]:
    lines = sorted(settlements, key=lambda s: (s.settlement_ref, s.source_record_id or ""))
    repeats: dict[str, int] = defaultdict(int)
    for line in lines:
        repeats[line.settlement_ref] += 1
    issues: list[MatchIssue] = []
    groups: dict[str, list[tuple[SettlementFact, OrderFact]]] = defaultdict(list)
    amounts: dict[str, int] = {}
    for line in lines:
        found = payments.get(line.provider_txn_id, [])
        order = orders.get(line.order_id)
        issue = _line_issue(line, found, order, repeats[line.settlement_ref])
        if issue is not None:
            issues.append(
                MatchIssue(
                    issue,
                    line.branch_id,
                    found[0].payment_id if len(found) == 1 else None,
                    order.order_id if order else None,
                    line.settlement_ref,
                    _records(line.source_record_id),
                )
            )
            continue
        assert order is not None
        groups[found[0].payment_id].append((line, order))
        amounts[found[0].payment_id] = found[0].amount_vnd
    matches: list[Match] = []
    for payment_id, group in groups.items():
        overflow = sum(line.amount_vnd for line, _ in group) > amounts[payment_id]
        for line, order in group:
            if overflow:  # the whole batch is untrustworthy, not just the last line
                issues.append(
                    MatchIssue(
                        IssueKind.PAYMENT_OVERFLOW,
                        line.branch_id,
                        payment_id,
                        order.order_id,
                        line.settlement_ref,
                        _records(line.source_record_id),
                    )
                )
            else:
                matches.append(
                    Match(
                        MatchKind.SETTLEMENT_1_TO_N,
                        payment_id,
                        order.order_id,
                        order.branch_id,
                        line.amount_vnd,
                        _records(line.source_record_id),
                        line.settlement_ref,
                    )
                )
    return matches, issues


def match_records(
    orders: Iterable[OrderFact],
    payments: Iterable[PaymentFact],
    settlements: Iterable[SettlementFact] = (),
) -> MatchResult:
    """Match one tenant's facts. Callers pass only records already inside task scope."""
    order_list = sorted(orders, key=lambda o: o.order_id)
    payment_list = sorted(payments, key=lambda p: p.payment_id)
    order_by_id = {o.order_id: o for o in order_list}
    if len(order_by_id) != len(order_list):
        raise ValueError("duplicate order_id")
    by_txn: dict[str, list[PaymentFact]] = defaultdict(list)
    for payment in payment_list:
        by_txn[payment.provider_txn_id].append(payment)

    matches, issues = _settlement_matches(settlements, by_txn, order_by_id)
    handled = {m.payment_id for m in matches} | {i.payment_id for i in issues if i.payment_id}
    for payment in payment_list:
        if payment.payment_id in handled:
            continue  # settlement data outranks a note
        named = referenced_order_ids(payment.reference_note, order_by_id)
        if len(named) != 1:
            continue  # zero or several codes: not an exact reference
        order = order_by_id[named[0]]
        if order.branch_id != payment.branch_scope:
            issues.append(
                MatchIssue(
                    IssueKind.CROSS_BRANCH,
                    payment.branch_scope,
                    payment.payment_id,
                    order.order_id,
                    source_record_ids=payment.source_record_ids,
                )
            )
            continue
        matches.append(
            Match(
                MatchKind.EXACT_ORDER_REF,
                payment.payment_id,
                order.order_id,
                order.branch_id,
                min(payment.amount_vnd, order.amount_vnd),
                payment.source_record_ids,
            )
        )

    matched_orders = {m.order_id for m in matches}
    handled = {m.payment_id for m in matches} | {i.payment_id for i in issues if i.payment_id}
    candidates = []
    for payment in payment_list:
        if payment.payment_id in handled or payment.effective_status != "Confirmed":
            continue
        paid_at = _instant(payment.occurred_at)
        candidates.extend(
            Match(
                MatchKind.AMOUNT_DATE_CANDIDATE,
                payment.payment_id,
                order.order_id,
                order.branch_id,
                order.amount_vnd,
                payment.source_record_ids,
            )
            for order in order_list
            if order.order_id not in matched_orders
            and order.branch_id == payment.branch_scope
            and order.amount_vnd == payment.amount_vnd
            and timedelta(0) <= paid_at - _instant(order.order_date) <= CANDIDATE_WINDOW
        )

    by_pair: dict[tuple[str, str], list[Match]] = defaultdict(list)
    for match in matches:
        by_pair[(match.payment_id, match.order_id)].append(match)
    return MatchResult(
        tuple(matches),
        tuple(candidates),
        tuple(issues),
        {pair: tuple(group) for pair, group in by_pair.items()},
    )
