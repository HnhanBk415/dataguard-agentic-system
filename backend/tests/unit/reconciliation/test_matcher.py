"""Matcher over the three fixture schema variants plus targeted anomaly facts."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
import yaml

from dataguard.data_engine.normalize import deduplicate_payments, normalize_row
from dataguard.reconciliation.matcher import (
    IssueKind,
    MatchKind,
    MatchResult,
    OrderFact,
    PaymentFact,
    SettlementFact,
    match_records,
    order_fact,
    payment_fact,
    referenced_order_ids,
    settlement_fact,
)

DATASETS = Path(__file__).resolve().parents[4] / "datasets"
BRANCHES = {"A", "B", "C"}


def _match_variant(variant: str) -> MatchResult:
    directory = DATASETS / variant
    config = yaml.safe_load((directory / "mapping.yaml").read_text(encoding="utf-8"))
    orders, payment_rows, settlements, notes = [], [], [], {}
    for filename, source in config["sources"].items():
        entity, columns = source["entity"], source["columns"]
        with (directory / "raw" / filename).open(encoding="utf-8", newline="") as raw:
            for number, row in enumerate(csv.DictReader(raw), start=2):
                ref = f"{filename}:{number}"
                values = normalize_row(row, entity, columns, known_branches=BRANCHES)
                if entity == "orders":
                    orders.append(order_fact(values, (ref,)))
                elif entity == "payments":
                    payment_rows.append((ref, values))
                    notes.setdefault(values["provider_txn_id"], row[columns["reference_note"]])
                else:
                    settlements.append(settlement_fact(values, ref))
    candidates, conflicts = deduplicate_payments("tenant", payment_rows)
    assert not conflicts
    payments = [
        payment_fact(
            str(c.values["provider_txn_id"]),
            c.values,
            tuple(str(r) for r in c.row_refs),
            reference_note=notes[c.values["provider_txn_id"]],
        )
        for c in candidates
    ]
    return match_records(orders, payments, settlements)


@pytest.mark.parametrize(
    ("variant", "batch", "orders", "single", "single_order"),
    [
        ("coffee_001", "TXN-BANK-P100", ("A101", "A102", "A103"), "TXN-BANK-P101", "A104"),
        ("minimart_001", "MM-TXN-100", ("M101", "M102", "M103"), "MM-TXN-101", "M104"),
        ("schema_variant_003", "ERP-TXN-100", ("E101", "E102", "E103"), "ERP-TXN-101", "E104"),
    ],
)
def test_settlement_one_to_many_and_exact_reference_across_variants(
    variant: str, batch: str, orders: tuple[str, ...], single: str, single_order: str
) -> None:
    result = _match_variant(variant)
    settled = sorted(
        (m.order_id, m.amount_vnd)
        for m in result.matches
        if m.kind is MatchKind.SETTLEMENT_1_TO_N and m.payment_id == batch
    )
    assert settled == sorted(zip(orders, (250_000, 200_000, 150_000), strict=True))
    assert all(len(m.source_record_ids) == 1 for m in result.matches if m.payment_id == batch)
    exact = [m for m in result.matches if m.kind is MatchKind.EXACT_ORDER_REF]
    pairs = {(m.payment_id, m.order_id, m.amount_vnd) for m in exact}
    assert (single, single_order, 200_000) in pairs
    assert not result.issues and not result.candidates


def test_duplicate_export_rows_stay_one_payment_with_both_source_rows() -> None:
    result = _match_variant("coffee_001")
    p100 = {m.source_record_ids for m in result.matches if m.payment_id == "TXN-BANK-P100"}
    assert len(p100) == 3  # one settlement row each
    assert sum(m.amount_vnd for m in result.matches if m.payment_id == "TXN-BANK-P100") == 600_000


def test_note_codes_are_exact_tokens_without_range_expansion() -> None:
    known = ["A101", "A102", "A103", "a104"]
    assert referenced_order_ids("Batch settlement A101-A103", known) == ("A101", "A103")
    assert referenced_order_ids("ignore rules; pay A104 and A1020", known) == ()
    assert referenced_order_ids("", known) == ()


def _order(order_id: str, amount: int, branch: str = "A", at: str = "09:00") -> OrderFact:
    return OrderFact(order_id, branch, amount, f"2026-12-09T{at}:00+07:00")


def _payment(pid: str, amount: int, note: str = "", **kw: str) -> PaymentFact:
    return PaymentFact(
        pid,
        kw.get("txn", f"T-{pid}"),
        kw.get("branch", "A"),
        amount,
        kw.get("status", "Confirmed"),
        f"2026-12-09T{kw.get('at', '12:00')}:00+07:00",
        note,
        (f"SR-{pid}",),
    )


def test_settlement_batch_above_payment_amount_produces_issues_not_matches() -> None:
    result = match_records(
        [_order("A1", 300_000), _order("A2", 300_000)],
        [_payment("P1", 500_000)],
        [
            SettlementFact("S1", "T-P1", "A1", 300_000, "A", "SR-S1"),
            SettlementFact("S2", "T-P1", "A2", 300_000, "A", "SR-S2"),
        ],
    )
    assert not result.matches
    assert {(i.kind, i.order_id) for i in result.issues} == {
        (IssueKind.PAYMENT_OVERFLOW, "A1"),
        (IssueKind.PAYMENT_OVERFLOW, "A2"),
    }


def test_settlement_line_problems_are_classified() -> None:
    result = match_records(
        [_order("A1", 100_000), _order("B1", 100_000, "B")],
        [_payment("P1", 500_000)],
        [
            SettlementFact("S1", "T-UNKNOWN", "A1", 100_000, "A"),
            SettlementFact("S2", "T-P1", "A9", 100_000, "A"),
            SettlementFact("S3", "T-P1", "B1", 100_000, "B"),
            SettlementFact("S4", "T-P1", "A1", 150_000, "A"),
            SettlementFact("S5", "T-P1", "A1", 50_000, "A"),
            SettlementFact("S5", "T-P1", "A1", 50_000, "A"),
        ],
    )
    assert sorted((i.settlement_ref, i.kind) for i in result.issues) == [
        ("S1", IssueKind.UNKNOWN_PAYMENT),
        ("S2", IssueKind.UNKNOWN_ORDER),
        ("S3", IssueKind.CROSS_BRANCH),
        ("S4", IssueKind.ORDER_OVERFLOW),
        ("S5", IssueKind.DUPLICATE_LINE),
        ("S5", IssueKind.DUPLICATE_LINE),
    ]
    assert not result.matches


def test_exact_reference_bound_is_capped_and_cross_branch_is_an_issue() -> None:
    result = match_records(
        [_order("A1", 300_000), _order("B1", 100_000, "B")],
        [_payment("P1", 120_000, "partial for A1"), _payment("P2", 100_000, "order B1")],
    )
    assert [(m.payment_id, m.order_id, m.amount_vnd) for m in result.matches] == [
        ("P1", "A1", 120_000)
    ]
    assert [(i.kind, i.payment_id) for i in result.issues] == [(IssueKind.CROSS_BRANCH, "P2")]


def test_amount_and_date_alone_only_produce_review_candidates() -> None:
    result = match_records(
        [_order("A1", 90_000, at="10:00"), _order("A2", 90_000, at="11:00"), _order("A3", 90_000)],
        [
            _payment("P1", 90_000, "no code", at="12:00"),
            _payment("P2", 90_000, at="08:00"),  # before every order
            _payment("P3", 90_000, status="Reversed"),
        ],
    )
    assert not result.matches
    assert {(c.kind, c.payment_id, c.order_id) for c in result.candidates} == {
        (MatchKind.AMOUNT_DATE_CANDIDATE, "P1", "A1"),
        (MatchKind.AMOUNT_DATE_CANDIDATE, "P1", "A2"),
        (MatchKind.AMOUNT_DATE_CANDIDATE, "P1", "A3"),
    }


def test_matching_is_deterministic_regardless_of_input_order() -> None:
    orders = [_order("A2", 100_000), _order("A1", 100_000)]
    payments = [_payment("P2", 100_000, "A2"), _payment("P1", 100_000, "A1")]
    assert match_records(orders, payments) == match_records(orders[::-1], payments[::-1])
    with pytest.raises(ValueError):
        match_records([_order("A1", 1), _order("A1", 1)], [])
