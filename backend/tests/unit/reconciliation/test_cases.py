"""Discrepancy classification and case building on the demo and edge-case fixtures."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
import yaml

from dataguard.data_engine.normalize import deduplicate_payments, normalize_row
from dataguard.reconciliation.cases import ReconciliationOutcome, build_cases, case_key, reconcile
from dataguard.reconciliation.discrepancy import DiscrepancyType, detect_discrepancies
from dataguard.reconciliation.matcher import (
    MatchKind,
    match_records,
    order_fact,
    payment_fact,
    settlement_fact,
)

DATASETS = Path(__file__).resolve().parents[4] / "datasets"
T = DiscrepancyType


def _facts(directory: Path):
    config = yaml.safe_load((directory / "mapping.yaml").read_text(encoding="utf-8"))
    orders, rows, settlements, notes = [], [], [], {}
    for filename, source in config["sources"].items():
        entity, columns = source["entity"], source["columns"]
        with (directory / "raw" / filename).open(encoding="utf-8", newline="") as raw:
            for number, row in enumerate(csv.DictReader(raw), start=2):
                ref = f"{filename}:{number}"
                values = normalize_row(row, entity, columns, known_branches={"A", "B", "C"})
                if entity == "orders":
                    orders.append(order_fact(values, (ref,)))
                elif entity == "payments":
                    rows.append((ref, values))
                    notes.setdefault(values["provider_txn_id"], row[columns["reference_note"]])
                else:
                    settlements.append(settlement_fact(values, ref))
    candidates, conflicts = deduplicate_payments("coffee-001", rows)
    assert not conflicts
    payments = [
        payment_fact(
            str(c.values["provider_txn_id"]),
            c.values,
            tuple(map(str, c.row_refs)),
            reference_note=notes[c.values["provider_txn_id"]],
        )
        for c in candidates
    ]
    return orders, payments, settlements


def _outcome(name: str) -> ReconciliationOutcome:
    directory = DATASETS / name if name == "coffee_001" else DATASETS / "scenarios" / name
    return reconcile("coffee-001", *_facts(directory))


def _kinds(outcome: ReconciliationOutcome) -> set[tuple[str, str, str]]:
    return {
        (
            c.discrepancy.kind.value,
            c.discrepancy.reason_code,
            c.discrepancy.order_id or c.discrepancy.payment_id or "",
        )
        for c in outcome.cases
    }


def test_demo_data_yields_ready_orders_and_the_known_duplicate() -> None:
    outcome = _outcome("coffee_001")
    assert _kinds(outcome) == {
        *{
            ("STATUS_MISMATCH", "FULLY_COVERED_NOT_PAID", o)
            for o in ("A101", "A102", "A103", "A104", "B201", "C301")
        },
        ("CONFIRMED_SOURCE_DUPLICATE", "REPEATED_EXPORT_ROWS", "TXN-BANK-P100"),
    }
    assert not any(c.discrepancy.review_only for c in outcome.cases)


def test_edge_fixture_produces_each_documented_case() -> None:
    outcome = _outcome("reconciliation_edge")
    assert _kinds(outcome) == {
        ("PARTIAL_PAYMENT", "COVERED_BELOW_PAYABLE", "D101"),
        ("AMBIGUOUS_MATCH", "MULTIPLE_CANDIDATES", "TXN-EDGE-02"),
        ("REVERSED_PAYMENT", "PAYMENT_REVERSED", "TXN-EDGE-03"),
        ("ALLOCATION_OVERFLOW", "PAYMENT_OVERFLOW", "D105"),
        ("ALLOCATION_OVERFLOW", "PAYMENT_OVERFLOW", "D106"),
        ("ALLOCATION_OVERFLOW", "ORDER_OVER_COVERED", "D107"),
        ("POSSIBLE_DUPLICATE", "SAME_AMOUNT_SHORT_WINDOW", "TXN-EDGE-06"),
    }
    by_kind = {c.discrepancy.kind: c.discrepancy for c in outcome.cases}
    assert by_kind[T.PARTIAL_PAYMENT].amount_vnd == 120_000
    review = {c.discrepancy.kind for c in outcome.cases if c.discrepancy.review_only}
    assert review == {
        T.AMBIGUOUS_MATCH,
        T.REVERSED_PAYMENT,
        T.ALLOCATION_OVERFLOW,
        T.POSSIBLE_DUPLICATE,
    }
    ambiguous = by_kind[T.AMBIGUOUS_MATCH]
    assert {m.kind for m in ambiguous.matches} == {MatchKind.AMOUNT_DATE_CANDIDATE}
    assert {m.order_id for m in ambiguous.matches} == {"D102", "D103"}


def test_single_amount_date_candidate_is_still_review_only() -> None:
    orders, payments, settlements = _facts(DATASETS / "scenarios" / "reconciliation_edge")
    orders = [o for o in orders if o.order_id != "D103"]
    found = detect_discrepancies(orders, payments, match_records(orders, payments, settlements))
    single = next(d for d in found if d.payment_id == "TXN-EDGE-02")
    assert (single.kind, single.reason_code, single.review_only) == (
        T.UNMATCHED_PAYMENT,
        "AMOUNT_DATE_CANDIDATE_ONLY",
        True,
    )


def test_case_ids_are_stable_and_carry_evidence_refs() -> None:
    first, second = _outcome("reconciliation_edge"), _outcome("reconciliation_edge")
    assert [c.case_id for c in first.cases] == [c.case_id for c in second.cases]
    assert len({c.case_id for c in first.cases}) == len(first.cases)
    orders, payments, settlements = _facts(DATASETS / "coffee_001")
    with_evidence = reconcile(
        "coffee-001",
        orders,
        payments,
        settlements,
        evidence_for=lambda m: [f"EV-{m.payment_id}-{m.order_id}"],
    )
    a101 = next(c for c in with_evidence.cases if c.discrepancy.order_id == "A101")
    summary = a101.summary()
    assert (summary.evidence_ids, summary.amount_vnd) == (["EV-TXN-BANK-P100-A101"], 250_000)
    assert summary.case_id.startswith("CASE-") and summary.status == "Open"
    other = case_key("other-tenant", a101.discrepancy)
    assert other != a101.idempotency_key


@pytest.mark.parametrize("variant", ["minimart_001", "schema_variant_003"])
def test_other_schema_variants_reconcile_without_review_cases(variant: str) -> None:
    outcome = reconcile("coffee-001", *_facts(DATASETS / variant))
    assert outcome.cases
    assert {c.discrepancy.kind for c in outcome.cases} == {T.STATUS_MISMATCH}
    assert build_cases("coffee-001", []) == ()
