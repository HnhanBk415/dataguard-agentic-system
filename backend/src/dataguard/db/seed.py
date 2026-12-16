"""Deterministic local demo seed & reset for DataGuard domain storage (BE-01A)."""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from dataguard.api.schemas import ConfirmMappingRequest
from dataguard.core.base import canonical_json, utc_now
from dataguard.data_engine.mapping import validate_mapping
from dataguard.data_engine.mapping_store import record_import_schema
from dataguard.db.connection import get_connection
from dataguard.db.migrations import apply_migrations

DEMO_TENANT_ID = "coffee-001"
DEMO_SEED_TIMESTAMP = "2026-12-09T17:00:00+00:00"
DEMO_DB_ID = "dataguard-demo-coffee-001"


def file_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of a raw source file without modifying it."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _load_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _ensure_safe_reset_path(db_path: Path, allowed_root: Path | None) -> None:
    resolved = db_path.resolve()
    if resolved.suffix not in {".sqlite", ".db"}:
        raise ValueError(f"Refusing to reset non-SQLite file path: {resolved}")
    if allowed_root is not None:
        root_resolved = allowed_root.resolve()
        try:
            resolved.relative_to(root_resolved)
        except ValueError as exc:
            raise ValueError(
                f"Refusing to reset DB outside allowed demo root ({root_resolved}): {resolved}"
            ) from exc


def _seed_mapping_history(
    conn: sqlite3.Connection,
    dataset: Path,
    hashes: dict[str, str],
    sources: dict[str, list[dict[str, str]]],
) -> int:
    """Restore only the original demo confirmations with matching bytes and no history."""
    config = yaml.safe_load((dataset / "mapping.yaml").read_text(encoding="utf-8"))
    if config["status"] != "confirmed":
        raise ValueError("expected confirmed seed fixture")
    missing = conn.execute(
        "SELECT i.* FROM imports i WHERE tenant_id=? AND schema_variant=? AND "
        "mapping_version=1 AND mapping_status='confirmed' AND uploaded_by='admin_coffee' "
        "AND created_at=? AND NOT EXISTS "
        "(SELECT 1 FROM mapping_versions WHERE import_id=i.import_id)"
        " AND NOT EXISTS (SELECT 1 FROM import_schemas WHERE import_id=i.import_id)",
        (DEMO_TENANT_ID, config["schema_variant"], DEMO_SEED_TIMESTAMP),
    ).fetchall()
    restored = 0
    for row in missing:
        name = row["filename"]
        if hashes.get(name) != row["file_sha256"]:
            continue
        fixture = config["sources"][name]
        records = sources[name]
        columns = tuple(records[0])
        mapping = validate_mapping(columns, fixture["entity"], fixture["columns"])
        branch_field = "branch_scope" if fixture["entity"] == "payments" else "branch_id"
        version = record_import_schema(
            conn,
            row["import_id"],
            file_sha256=hashes[name],
            columns=columns,
            branch_ids=sorted({r[mapping[branch_field]] for r in records}),
        )
        request = ConfirmMappingRequest(
            source_version=version,
            schema_variant=config["schema_variant"],
            entity=fixture["entity"],
            column_mapping=mapping,
        )
        conn.execute(
            "INSERT INTO mapping_versions "
            "(mapping_id,import_id,version,mapping_json,status,confirmed_by,confirmed_at) "
            "VALUES (?,?,1,?,'confirmed',?,?)",
            (
                f"seed:{row['import_id']}:1",
                row["import_id"],
                canonical_json(request),
                row["uploaded_by"],
                DEMO_SEED_TIMESTAMP,
            ),
        )
        restored += 1
    return restored


def seed_demo_database(
    db_path: Path | str,
    datasets_dir: Path | str,
    *,
    reset: bool = False,
    allowed_reset_root: Path | None = None,
) -> dict[str, Any]:
    """Migrate and deterministically seed the canonical demo baseline (IMPLEMENTATION_PLAN §5).

    Seeds branches A/B/C, orders A101-A104 (800,000 VND total in A) + B201 + C301,
    canonical payments P100 (600,000 VND, deduplicated across 2 raw rows), P101 (200,000 VND),
    P201 (150,000 VND), P301 (180,000 VND), settlement records, verified evidence, provenance
    edges, and zero initial payment_allocations.
    """
    target_db = Path(db_path)
    raw_dir = Path(datasets_dir) / "coffee_001" / "raw"
    pos_csv = raw_dir / "pos_orders.csv"
    bank_csv = raw_dir / "bank_statement.csv"
    settlement_csv = raw_dir / "settlement.csv"

    for required_file in (pos_csv, bank_csv, settlement_csv):
        if not required_file.exists():
            raise FileNotFoundError(f"Required demo raw fixture missing: {required_file}")

    if reset:
        _ensure_safe_reset_path(target_db, allowed_reset_root)
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = Path(f"{target_db}{suffix}")
            if candidate.exists():
                candidate.unlink()

    pos_hash = file_sha256(pos_csv)
    bank_hash = file_sha256(bank_csv)
    settlement_hash = file_sha256(settlement_csv)

    pos_rows = _load_csv_rows(pos_csv)
    bank_rows = _load_csv_rows(bank_csv)
    settlement_rows = _load_csv_rows(settlement_csv)
    hashes = {
        pos_csv.name: pos_hash,
        bank_csv.name: bank_hash,
        settlement_csv.name: settlement_hash,
    }
    sources = {
        pos_csv.name: pos_rows,
        bank_csv.name: bank_rows,
        settlement_csv.name: settlement_rows,
    }

    conn = get_connection(target_db)
    try:
        applied = apply_migrations(conn, groups=("domain", "workflow"))

        existing_state = conn.execute("SELECT db_id FROM system_state WHERE id = 1").fetchone()
        if existing_state is not None:
            if existing_state["db_id"] == DEMO_DB_ID:
                conn.execute("BEGIN IMMEDIATE")
                with conn:
                    if _seed_mapping_history(conn, raw_dir.parent, hashes, sources):
                        conn.execute(
                            "UPDATE system_state SET data_version=data_version+1, updated_at=? "
                            "WHERE id=1",
                            (utc_now().isoformat(),),
                        )
            return {
                "seeded": False,
                "already_initialized": True,
                "db_path": str(target_db.resolve()),
                "applied_migrations": applied,
            }

        with conn:
            conn.execute(
                """
                INSERT INTO system_state (id, db_id, data_version, schema_version, updated_at)
                VALUES (1, ?, 1, 'domain-0001', ?)
                """,
                (DEMO_DB_ID, utc_now().isoformat()),
            )

            branches = [
                ("A", DEMO_TENANT_ID, "Chi nhánh A - Quận 1", DEMO_SEED_TIMESTAMP),
                ("B", DEMO_TENANT_ID, "Chi nhánh B - Quận 3", DEMO_SEED_TIMESTAMP),
                ("C", DEMO_TENANT_ID, "Chi nhánh C - Thủ Đức", DEMO_SEED_TIMESTAMP),
            ]
            conn.executemany(
                "INSERT INTO branches (branch_id, tenant_id, name, created_at) VALUES (?, ?, ?, ?)",
                branches,
            )

            imports = [
                (
                    "IMP-POS-001",
                    DEMO_TENANT_ID,
                    "csv",
                    "pos_orders.csv",
                    pos_hash,
                    "coffee_001_v1",
                    1,
                    "confirmed",
                    len(pos_rows),
                    "admin_coffee",
                    DEMO_SEED_TIMESTAMP,
                ),
                (
                    "IMP-BANK-001",
                    DEMO_TENANT_ID,
                    "csv",
                    "bank_statement.csv",
                    bank_hash,
                    "coffee_001_v1",
                    1,
                    "confirmed",
                    len(bank_rows),
                    "admin_coffee",
                    DEMO_SEED_TIMESTAMP,
                ),
                (
                    "IMP-STL-001",
                    DEMO_TENANT_ID,
                    "csv",
                    "settlement.csv",
                    settlement_hash,
                    "coffee_001_v1",
                    1,
                    "confirmed",
                    len(settlement_rows),
                    "admin_coffee",
                    DEMO_SEED_TIMESTAMP,
                ),
            ]
            conn.executemany(
                """
                INSERT INTO imports (
                    import_id, tenant_id, source_type, filename, file_sha256,
                    schema_variant, mapping_version, mapping_status, row_count,
                    uploaded_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                imports,
            )
            _seed_mapping_history(conn, raw_dir.parent, hashes, sources)

            # Seed raw POS source_records + canonical orders
            for idx, row in enumerate(pos_rows, start=2):
                src_rec_id = f"SR-POS-{idx:03d}"
                normalized = {
                    "order_id": row["order_id"],
                    "branch_id": row["branch_id"],
                    "order_date": row["order_date"],
                    "amount_vnd": int(row["amount_vnd"]),
                    "currency": row["currency"],
                    "payment_status": row["payment_status"],
                }
                conn.execute(
                    """
                    INSERT INTO source_records (
                        source_record_id, import_id, tenant_id, branch_id, source_hash,
                        sheet_name, row_number, record_pk, raw_payload_json, normalized_json,
                        created_at
                    ) VALUES (?, 'IMP-POS-001', ?, ?, ?, NULL, ?, ?, ?, ?, ?)
                    """,
                    (
                        src_rec_id,
                        DEMO_TENANT_ID,
                        row["branch_id"],
                        pos_hash,
                        idx,
                        row["order_id"],
                        json.dumps(row, sort_keys=True),
                        json.dumps(normalized, sort_keys=True),
                        DEMO_SEED_TIMESTAMP,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO orders (
                        order_id, tenant_id, branch_id, order_date, amount_vnd,
                        currency, payment_status, row_version, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        row["order_id"],
                        DEMO_TENANT_ID,
                        row["branch_id"],
                        row["order_date"],
                        int(row["amount_vnd"]),
                        row["currency"],
                        row["payment_status"],
                        DEMO_SEED_TIMESTAMP,
                    ),
                )

            # Seed raw bank source_records + canonical deduplicated payments + links
            txn_to_payment = {
                "TXN-BANK-P100": "P100",
                "TXN-BANK-P101": "P101",
                "TXN-BANK-P201": "P201",
                "TXN-BANK-P301": "P301",
            }
            inserted_payments: set[str] = set()
            payment_primary_src: dict[str, tuple[str, int]] = {}
            for idx, row in enumerate(bank_rows, start=2):
                src_rec_id = f"SR-BANK-{idx:03d}"
                payment_id = txn_to_payment[row["provider_txn_id"]]
                normalized = {
                    "payment_id": payment_id,
                    "provider_id": row["provider_id"],
                    "provider_txn_id": row["provider_txn_id"],
                    "branch_scope": row["branch_scope"],
                    "amount_vnd": int(row["amount_vnd"]),
                    "currency": row["currency"],
                    "effective_status": row["status"],
                    "occurred_at": row["occurred_at"],
                }
                conn.execute(
                    """
                    INSERT INTO source_records (
                        source_record_id, import_id, tenant_id, branch_id, source_hash,
                        sheet_name, row_number, record_pk, raw_payload_json, normalized_json,
                        created_at
                    ) VALUES (?, 'IMP-BANK-001', ?, ?, ?, NULL, ?, ?, ?, ?, ?)
                    """,
                    (
                        src_rec_id,
                        DEMO_TENANT_ID,
                        row["branch_scope"],
                        bank_hash,
                        idx,
                        row["provider_txn_id"],
                        json.dumps(row, sort_keys=True),
                        json.dumps(normalized, sort_keys=True),
                        DEMO_SEED_TIMESTAMP,
                    ),
                )
                if payment_id not in inserted_payments:
                    conn.execute(
                        """
                        INSERT INTO payments (
                            payment_id, tenant_id, provider_id, provider_txn_id,
                            branch_scope, amount_vnd, currency, effective_status,
                            occurred_at, source_version
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                        """,
                        (
                            payment_id,
                            DEMO_TENANT_ID,
                            row["provider_id"],
                            row["provider_txn_id"],
                            row["branch_scope"],
                            int(row["amount_vnd"]),
                            row["currency"],
                            row["status"],
                            row["occurred_at"],
                        ),
                    )
                    inserted_payments.add(payment_id)
                    payment_primary_src[payment_id] = (src_rec_id, idx)

                conn.execute(
                    """
                    INSERT INTO payment_source_links (
                        link_id, tenant_id, payment_id, source_record_id,
                        verified_by_rule, created_at
                    ) VALUES (?, ?, ?, ?, 'R08_PROVIDER_TXN_IDENTITY', ?)
                    """,
                    (
                        f"PSL-{payment_id}-{idx:03d}",
                        DEMO_TENANT_ID,
                        payment_id,
                        src_rec_id,
                        DEMO_SEED_TIMESTAMP,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO evidence_edges (
                        edge_id, tenant_id, edge_type, from_node_type, from_node_id,
                        to_node_type, to_node_id, version, created_at
                    ) VALUES (
                        ?, ?, 'EXTRACTED_FROM', 'SourceRecord', ?,
                        'Source', 'IMP-BANK-001', 1, ?
                    )
                    """,
                    (f"ED-EXT-{src_rec_id}", DEMO_TENANT_ID, src_rec_id, DEMO_SEED_TIMESTAMP),
                )
                conn.execute(
                    """
                    INSERT INTO evidence_edges (
                        edge_id, tenant_id, edge_type, from_node_type, from_node_id,
                        to_node_type, to_node_id, version, created_at
                    ) VALUES (?, ?, 'REPRESENTS', 'SourceRecord', ?, 'CanonicalEntity', ?, 1, ?)
                    """,
                    (
                        f"ED-REP-{src_rec_id}",
                        DEMO_TENANT_ID,
                        src_rec_id,
                        payment_id,
                        DEMO_SEED_TIMESTAMP,
                    ),
                )

            # Seed settlement rows (P100 -> A101, A102, A103) + verified evidence + edges
            for idx, row in enumerate(settlement_rows, start=2):
                src_rec_id = f"SR-STL-{idx:03d}"
                payment_id = txn_to_payment[row["provider_txn_id"]]
                order_id = row["order_id"]
                amount_vnd = int(row["allocated_amount_vnd"])
                evidence_id = f"EV-{payment_id}-{order_id}"

                conn.execute(
                    """
                    INSERT INTO source_records (
                        source_record_id, import_id, tenant_id, branch_id, source_hash,
                        sheet_name, row_number, record_pk, raw_payload_json, normalized_json,
                        created_at
                    ) VALUES (?, 'IMP-STL-001', ?, ?, ?, NULL, ?, ?, ?, ?, ?)
                    """,
                    (
                        src_rec_id,
                        DEMO_TENANT_ID,
                        row["branch_id"],
                        settlement_hash,
                        idx,
                        row["settlement_ref"],
                        json.dumps(row, sort_keys=True),
                        json.dumps(
                            {
                                "payment_id": payment_id,
                                "order_id": order_id,
                                "amount_vnd": amount_vnd,
                                "branch_id": row["branch_id"],
                            },
                            sort_keys=True,
                        ),
                        DEMO_SEED_TIMESTAMP,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO evidence (
                        evidence_id, tenant_id, branch_scope_json, relation, claim,
                        source_id, source_record_id, source_hash, locator_json,
                        payment_id, order_id, amount_bound_vnd, classification,
                        allowed_uses_json, eligibility, evidence_version, revoked, created_at
                    ) VALUES (
                        ?, ?, ?, 'SETTLEMENT_1_TO_N', ?,
                        'IMP-STL-001', ?, ?, ?,
                        ?, ?, ?, 'financial_data',
                        ?, 'VERIFIED_FOR_ALLOCATION', 1, 0, ?
                    )
                    """,
                    (
                        evidence_id,
                        DEMO_TENANT_ID,
                        json.dumps([row["branch_id"]]),
                        f"Verified settlement allocates {amount_vnd} VND "
                        f"from {payment_id} to {order_id}",
                        src_rec_id,
                        settlement_hash,
                        json.dumps(
                            {
                                "source_id": "IMP-STL-001",
                                "source_type": "csv",
                                "source_hash": settlement_hash,
                                "row": idx,
                                "record_pk": row["settlement_ref"],
                            },
                            sort_keys=True,
                        ),
                        payment_id,
                        order_id,
                        amount_vnd,
                        json.dumps(["reconciliation", "allocation"]),
                        DEMO_SEED_TIMESTAMP,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO settlement_records (
                        settlement_id, tenant_id, payment_id, order_id, amount_vnd,
                        source_record_id, evidence_id, eligibility, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'VERIFIED_FOR_ALLOCATION', ?)
                    """,
                    (
                        row["settlement_ref"],
                        DEMO_TENANT_ID,
                        payment_id,
                        order_id,
                        amount_vnd,
                        src_rec_id,
                        evidence_id,
                        DEMO_SEED_TIMESTAMP,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO evidence_edges (
                        edge_id, tenant_id, edge_type, from_node_type, from_node_id,
                        to_node_type, to_node_id, version, created_at
                    ) VALUES (?, ?, 'MATCHED_BY', 'CanonicalEntity', ?, 'Evidence', ?, 1, ?)
                    """,
                    (
                        f"ED-MAT-{evidence_id}",
                        DEMO_TENANT_ID,
                        order_id,
                        evidence_id,
                        DEMO_SEED_TIMESTAMP,
                    ),
                )

            # Seed exact bank reference evidence for P101->A104, P201->B201, P301->C301
            exact_pairs = [
                ("P101", "A104", "A", 200000),
                ("P201", "B201", "B", 150000),
                ("P301", "C301", "C", 180000),
            ]
            for payment_id, order_id, branch_id, amount_vnd in exact_pairs:
                src_rec_id, row_num = payment_primary_src[payment_id]
                evidence_id = f"EV-{payment_id}-{order_id}"
                conn.execute(
                    """
                    INSERT INTO evidence (
                        evidence_id, tenant_id, branch_scope_json, relation, claim,
                        source_id, source_record_id, source_hash, locator_json,
                        payment_id, order_id, amount_bound_vnd, classification,
                        allowed_uses_json, eligibility, evidence_version, revoked, created_at
                    ) VALUES (
                        ?, ?, ?, 'EXACT_ORDER_REF', ?,
                        'IMP-BANK-001', ?, ?, ?,
                        ?, ?, ?, 'financial_data',
                        ?, 'VERIFIED_FOR_ALLOCATION', 1, 0, ?
                    )
                    """,
                    (
                        evidence_id,
                        DEMO_TENANT_ID,
                        json.dumps([branch_id]),
                        f"Confirmed bank reference matches {payment_id} "
                        f"({amount_vnd} VND) to {order_id}",
                        src_rec_id,
                        bank_hash,
                        json.dumps(
                            {
                                "source_id": "IMP-BANK-001",
                                "source_type": "csv",
                                "source_hash": bank_hash,
                                "row": row_num,
                                "record_pk": payment_id,
                            },
                            sort_keys=True,
                        ),
                        payment_id,
                        order_id,
                        amount_vnd,
                        json.dumps(["reconciliation", "allocation"]),
                        DEMO_SEED_TIMESTAMP,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO evidence_edges (
                        edge_id, tenant_id, edge_type, from_node_type, from_node_id,
                        to_node_type, to_node_id, version, created_at
                    ) VALUES (?, ?, 'MATCHED_BY', 'CanonicalEntity', ?, 'Evidence', ?, 1, ?)
                    """,
                    (
                        f"ED-MAT-{evidence_id}",
                        DEMO_TENANT_ID,
                        order_id,
                        evidence_id,
                        DEMO_SEED_TIMESTAMP,
                    ),
                )

        return {
            "seeded": True,
            "already_initialized": False,
            "db_path": str(target_db.resolve()),
            "applied_migrations": applied,
            "raw_hashes": {
                "pos_orders.csv": pos_hash,
                "bank_statement.csv": bank_hash,
                "settlement.csv": settlement_hash,
            },
        }
    finally:
        conn.close()
