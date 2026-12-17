"""Provenance edges, evidence tracing, and the demo seed going through the pipeline."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import yaml

from dataguard.core.evidence import ProvenanceEdge
from dataguard.core.settings import load_settings
from dataguard.data_engine.loaders import load_source_file
from dataguard.data_engine.normalize import deduplicate_payments, normalize_row
from dataguard.db.connection import get_connection
from dataguard.db.seed import file_sha256, seed_demo_database
from dataguard.evidence.graph import EdgeConflict, record_edges, trace_evidence
from dataguard.reconciliation.cases import reconcile
from dataguard.reconciliation.matcher import order_fact, payment_fact, settlement_fact

DATASETS = load_settings().resolved_datasets_dir
TENANT = "coffee-001"


def _seed(tmp_path: Path, name: str = "seed.sqlite") -> Path:
    db = tmp_path / name
    seed_demo_database(db, DATASETS, reset=True, allowed_reset_root=tmp_path)
    return db


def _dump(db: Path, table: str) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
    finally:
        conn.close()


def test_every_seeded_evidence_traces_back_to_intact_source_rows(tmp_path: Path) -> None:
    conn = get_connection(_seed(tmp_path), read_only=True)
    ids = [r[0] for r in conn.execute("SELECT evidence_id FROM evidence ORDER BY 1")]
    assert ids == [
        "EV-P100-A101",
        "EV-P100-A102",
        "EV-P100-A103",
        "EV-P101-A104",
        "EV-P201-B201",
        "EV-P301-C301",
        "EVD-P100",
    ]
    for evidence_id in ids:
        assert trace_evidence(conn, TENANT, evidence_id).verified, evidence_id

    trace = trace_evidence(conn, TENANT, "EV-P100-A101")
    assert trace.entities == ("A101", "P100")
    assert (trace.evidence_row.filename, trace.evidence_row.row_number) == ("settlement.csv", 2)
    assert [r.source_record_id for r in trace.entity_rows["P100"]] == ["SR-BANK-002", "SR-BANK-003"]
    assert [r.record_pk for r in trace.entity_rows["A101"]] == ["A101"]
    assert not trace_evidence(conn, "other-tenant", "EV-P100-A101").verified
    conn.close()


def test_seed_is_deterministic_and_never_touches_raw_files(tmp_path: Path) -> None:
    raw = DATASETS / "coffee_001" / "raw"
    before = {p.name: file_sha256(p) for p in raw.iterdir()}
    first, second = _seed(tmp_path, "a.sqlite"), _seed(tmp_path, "b.sqlite")
    for table in (
        "source_records",
        "payments",
        "orders",
        "evidence",
        "evidence_edges",
        "settlement_records",
        "payment_source_links",
    ):
        assert _dump(first, table) == _dump(second, table), table
    assert {p.name: file_sha256(p) for p in raw.iterdir()} == before
    settlements = _dump(first, "settlement_records")
    assert [(r[0], r[2], r[3], r[4], r[6]) for r in settlements] == [
        ("STL-001", "P100", "A101", 250_000, "EV-P100-A101"),
        ("STL-002", "P100", "A102", 200_000, "EV-P100-A102"),
        ("STL-003", "P100", "A103", 150_000, "EV-P100-A103"),
    ]


def test_broken_provenance_is_reported_not_trusted(tmp_path: Path) -> None:
    db = _seed(tmp_path)
    conn = get_connection(db)
    with conn:
        conn.execute(
            """INSERT INTO evidence SELECT 'EV-ORPHAN', tenant_id, branch_scope_json, relation,
               claim, 'IMP-POS-001', source_record_id, source_hash, locator_json, payment_id,
               order_id, amount_bound_vnd, classification, allowed_uses_json, eligibility,
               evidence_version, revoked, created_at FROM evidence
               WHERE evidence_id = 'EV-P100-A101'"""
        )
    trace = trace_evidence(conn, TENANT, "EV-ORPHAN")
    assert not trace.verified
    assert set(trace.problems) == {
        "evidence source does not match its cited row",
        "MATCHED_BY edges do not match the evidence pair",
    }
    moved = ProvenanceEdge(
        edge_id="ED-MAT-A101-EV-P100-A101",
        edge_type="MATCHED_BY",
        from_node_type="CanonicalEntity",
        from_node_id="A102",
        to_node_type="Evidence",
        to_node_id="EV-P100-A101",
    )
    with pytest.raises(EdgeConflict):
        conn.execute("BEGIN IMMEDIATE")
        with conn:
            record_edges(conn, TENANT, [moved], "2026-12-09T17:00:00+00:00")
    conn.close()


def test_edge_fixture_reconciles_identically_from_xlsx_and_sqlite() -> None:
    directory = DATASETS / "scenarios" / "reconciliation_edge"
    config = yaml.safe_load((directory / "mapping.yaml").read_text(encoding="utf-8"))
    files = {
        "pos_orders.csv": ("raw_mixed/pos_orders.xlsx", "xlsx"),
        "bank_statement.csv": ("raw_mixed/bank_statement.sqlite", "sqlite"),
        "settlement.csv": ("raw/settlement.csv", "csv"),
    }

    def run(mixed: bool):
        orders, rows, settlements, notes = [], [], [], {}
        for name, spec in config["sources"].items():
            path, kind = files[name] if mixed else (f"raw/{name}", "csv")
            for row in load_source_file(path, kind, root=directory).tables[0].rows:
                ref = f"{name}:{row.row_number}"
                values = normalize_row(
                    row.values, spec["entity"], spec["columns"], known_branches={"A", "B"}
                )
                if spec["entity"] == "orders":
                    orders.append(order_fact(values, (ref,)))
                elif spec["entity"] == "payments":
                    rows.append((ref, values))
                    notes[values["provider_txn_id"]] = row.values["reference_note"]
                else:
                    settlements.append(settlement_fact(values, ref))
        payments = [
            payment_fact(
                str(c.values["provider_txn_id"]),
                c.values,
                (),
                reference_note=notes[c.values["provider_txn_id"]],
            )
            for c in deduplicate_payments(TENANT, rows)[0]
        ]
        return {
            (c.discrepancy.kind.value, c.discrepancy.order_id, c.discrepancy.payment_id)
            for c in reconcile(TENANT, orders, payments, settlements).cases
        }

    assert run(mixed=True) == run(mixed=False)
    assert len(run(mixed=True)) == 7
