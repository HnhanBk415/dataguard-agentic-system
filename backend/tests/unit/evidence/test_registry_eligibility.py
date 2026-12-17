"""Evidence registry and eligibility, rebuilt from the seeded source rows."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from dataguard.core.evidence import EvidenceEligibility, EvidenceRelation, SourceLocator
from dataguard.core.settings import load_settings
from dataguard.db.connection import get_connection
from dataguard.db.seed import seed_demo_database
from dataguard.evidence.eligibility import Allocation, compute_eligibility
from dataguard.evidence.registry import (
    EvidenceConflict,
    build_evidence,
    evidence_lookup,
    record_evidence,
)
from dataguard.reconciliation.cases import reconcile
from dataguard.reconciliation.matcher import (
    MatchKind,
    MatchResult,
    OrderFact,
    PaymentFact,
    SettlementFact,
    match_records,
    order_fact,
    payment_fact,
)

V = EvidenceEligibility


@pytest.fixture()
def conn(tmp_path: Path):
    db = tmp_path / "ev.sqlite"
    seed_demo_database(
        db, load_settings().resolved_datasets_dir, reset=True, allowed_reset_root=tmp_path
    )
    connection = get_connection(db)
    yield connection
    connection.close()


def _facts(conn: sqlite3.Connection):
    """Test-side view of the seeded rows; branch 9 moves this into the pipeline."""
    records = conn.execute(
        "SELECT s.*, i.source_type FROM source_records s JOIN imports i USING (import_id)"
    ).fetchall()
    locators = {
        r["source_record_id"]: SourceLocator(
            source_id=r["import_id"],
            source_type=r["source_type"],
            source_hash=r["source_hash"],
            row=r["row_number"],
            record_pk=r["record_pk"],
        )
        for r in records
    }
    by_pk = {(r["import_id"], r["record_pk"]): r for r in records}
    orders = [
        OrderFact(
            o["order_id"],
            o["branch_id"],
            o["amount_vnd"],
            o["order_date"],
            o["payment_status"],
            (by_pk[("IMP-POS-001", o["order_id"])]["source_record_id"],),
        )
        for o in conn.execute("SELECT * FROM orders")
    ]
    payments = []
    for p in conn.execute("SELECT * FROM payments"):
        rows = conn.execute(
            "SELECT s.* FROM payment_source_links l JOIN source_records s USING (source_record_id)"
            " WHERE l.payment_id = ? ORDER BY s.row_number",
            (p["payment_id"],),
        ).fetchall()
        note = json.loads(rows[0]["raw_payload_json"])["reference_note"]
        payments.append(
            PaymentFact(
                p["payment_id"],
                p["provider_txn_id"],
                p["branch_scope"],
                p["amount_vnd"],
                p["effective_status"],
                p["occurred_at"],
                note,
                tuple(r["source_record_id"] for r in rows),
            )
        )
    settlements = [
        SettlementFact(
            raw["settlement_ref"],
            raw["provider_txn_id"],
            raw["order_id"],
            int(raw["allocated_amount_vnd"]),
            raw["branch_id"],
            r["source_record_id"],
        )
        for r in records
        if r["import_id"] == "IMP-STL-001"
        for raw in [json.loads(r["raw_payload_json"])]
    ]
    return orders, payments, settlements, locators


def test_pipeline_reproduces_seeded_evidence_and_adds_duplicate_record(conn) -> None:
    orders, payments, settlements, locators = _facts(conn)
    result = match_records(orders, payments, settlements)
    evidence = build_evidence("coffee-001", result, payments, locators)
    verified = {
        e.evidence_id: e.amount_bound_vnd
        for e in evidence
        if e.eligibility is V.VERIFIED_FOR_ALLOCATION
    }
    assert verified == {
        "EV-P100-A101": 250_000,
        "EV-P100-A102": 200_000,
        "EV-P100-A103": 150_000,
        "EV-P101-A104": 200_000,
        "EV-P201-B201": 150_000,
        "EV-P301-C301": 180_000,
    }
    duplicate = next(e for e in evidence if e.relation is EvidenceRelation.SOURCE_DUPLICATE)
    assert (duplicate.evidence_id, duplicate.eligibility) == ("EVD-P100", V.INELIGIBLE)
    assert not any("Batch settlement" in e.claim or "Payment for" in e.claim for e in evidence)

    conn.execute("BEGIN IMMEDIATE")
    with conn:
        assert record_evidence(conn, evidence) == 0  # the seed already ran this pipeline
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        assert record_evidence(conn, evidence) == 0
    tampered = evidence[0].model_copy(update={"amount_bound_vnd": 1})
    with pytest.raises(EvidenceConflict):
        conn.execute("BEGIN IMMEDIATE")
        with conn:
            record_evidence(conn, [tampered])
    with pytest.raises(RuntimeError):
        record_evidence(conn, evidence)


def test_cases_carry_the_evidence_ids_of_their_relations(conn) -> None:
    orders, payments, settlements, locators = _facts(conn)
    evidence = build_evidence(
        "coffee-001", match_records(orders, payments, settlements), payments, locators
    )
    outcome = reconcile(
        "coffee-001", orders, payments, settlements, evidence_for=evidence_lookup(evidence)
    )
    by_order = {c.discrepancy.order_id: c.evidence_ids for c in outcome.cases}
    assert by_order["A102"] == ("EV-P100-A102",)
    assert by_order["C301"] == ("EV-P301-C301",)


def test_eligible_links_subtract_active_allocations_and_skip_untrusted(conn) -> None:
    orders, payments, settlements, locators = _facts(conn)
    evidence = build_evidence(
        "coffee-001", match_records(orders, payments, settlements), payments, locators
    )
    allocations = [
        Allocation("P100", "A101", 100_000),
        Allocation("P100", "A102", 50_000, status="Released"),
        Allocation("P201", "B201", 200_000),  # beyond the 150k bound
    ]
    result = compute_eligibility(evidence, payments, orders, allocations)
    links = {(lk.payment_id, lk.order_id): lk for lk in result.links}
    assert (
        links[("P100", "A101")].existing_allocated_vnd,
        links[("P100", "A101")].remaining_bound_vnd,
    ) == (100_000, 150_000)
    assert links[("P100", "A102")].remaining_bound_vnd == 200_000
    assert result.over_allocated == (("P201", "B201"),)
    assert ("P201", "B201") not in links
    assert (result.payment_remaining_vnd["P100"], result.order_remaining_vnd["A101"]) == (
        500_000,
        150_000,
    )

    revoked = [
        e.model_copy(update={"capability": e.capability.model_copy(update={"revoked": True})})
        if e.evidence_id == "EV-P101-A104"
        else e
        for e in evidence
    ]
    assert ("P101", "A104") not in {
        (lk.payment_id, lk.order_id) for lk in compute_eligibility(revoked, payments, orders).links
    }


@pytest.mark.parametrize(
    ("payment_currency", "order_currency", "allowed_uses", "eligible"),
    [
        ("VND", "VND", ["allocation"], True),
        ("VND", "VND", ["review"], False),
        ("USD", "VND", ["allocation"], False),
        ("VND", "USD", ["allocation"], False),
        ("USD", "USD", ["allocation"], False),
    ],
)
def test_manual_evidence_requires_allocation_use_and_vnd(
    payment_currency, order_currency, allowed_uses, eligible
) -> None:
    order = order_fact(
        {
            "order_id": "D1",
            "branch_id": "A",
            "amount_vnd": 100,
            "order_date": "2026-12-10T10:00:00+07:00",
            "payment_status": "Pending",
            "currency": order_currency,
        }
    )
    payment = payment_fact(
        "P1",
        {
            "provider_txn_id": "T1",
            "branch_scope": "A",
            "amount_vnd": 100,
            "occurred_at": "2026-12-10T11:00:00+07:00",
            "effective_status": "Confirmed",
            "currency": payment_currency,
        },
        ("r1",),
        reference_note="D1",
    )
    locators = {"r1": SourceLocator(source_id="I", source_type="csv", source_hash="h", row=2)}
    (evidence,) = build_evidence("t", match_records([order], [payment]), [payment], locators)
    manual = evidence.model_copy(
        update={
            "relation": EvidenceRelation.MANUAL_CONFIRMATION,
            "eligibility": V.CONFIRMED_MANUAL,
            "capability": evidence.capability.model_copy(update={"allowed_uses": allowed_uses}),
        }
    )
    links = compute_eligibility([manual], [payment], [order]).links
    assert len(links) == int(eligible)


def test_review_reversal_and_missing_provenance_are_never_allocatable() -> None:
    orders = [
        OrderFact("D1", "A", 90_000, "2026-12-10T10:00:00+07:00"),
        OrderFact("D2", "A", 150_000, "2026-12-10T10:00:00+07:00"),
    ]
    payments = [
        PaymentFact("P1", "T1", "A", 90_000, "Confirmed", "2026-12-10T11:00:00+07:00", "", ("r1",)),
        PaymentFact(
            "P2", "T2", "A", 150_000, "Reversed", "2026-12-10T11:00:00+07:00", "D2", ("r2",)
        ),
    ]
    locators = {
        r: SourceLocator(source_id="I", source_type="csv", source_hash="h", row=2)
        for r in ("r1", "r2")
    }
    result = match_records(orders, payments)
    evidence = build_evidence("t", result, payments, locators)
    status = {(e.evidence_id, e.relation, e.eligibility) for e in evidence}
    assert status == {
        ("EVC-P1-D1", EvidenceRelation.AMOUNT_DATE_HEURISTIC, V.REVIEW_ONLY),
        ("EVX-P2-D2", EvidenceRelation.EXACT_ORDER_REF, V.INELIGIBLE),
        ("EVR-P2", EvidenceRelation.REVERSAL, V.INELIGIBLE),
    }
    assert compute_eligibility(evidence, payments, orders).links == ()
    assert compute_eligibility(evidence, payments, orders).payment_remaining_vnd["P2"] == 0
    with pytest.raises(ValueError):
        build_evidence("t", result, payments, {"r1": locators["r1"]})
    assert MatchResult() == match_records([], [])
    assert all(m.kind is MatchKind.AMOUNT_DATE_CANDIDATE for m in result.candidates)
