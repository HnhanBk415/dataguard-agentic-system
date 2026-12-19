"""Domain migrations, source immutability, demo seed, snapshot isolation, and 3-schema fixtures."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import yaml

from dataguard.core.settings import load_settings
from dataguard.db.connection import create_readonly_snapshot, get_connection, get_db_identity
from dataguard.db.migrations import apply_migrations, list_applied_migrations
from dataguard.db.seed import file_sha256, seed_demo_database


def test_domain_migrations_idempotent_and_fk_enforced(tmp_path: Path) -> None:
    db_file = tmp_path / "test_domain.sqlite"
    conn = get_connection(db_file)
    try:
        applied_first = apply_migrations(conn)
        assert applied_first == [
            "domain/0001_initial_domain.sql",
            "domain/0002_import_schemas.sql",
            "domain/0003_import_receipts.sql",
            "domain/0004_duplicate_flags.sql",
            "domain/0005_import_header_row.sql",
            "workflow/0001_initial_workflow.sql",
            "workflow/0002_run_inspection.sql",
            "workflow/0003_intake_and_invitations.sql",
        ]
        assert apply_migrations(conn) == []
        assert len(list_applied_migrations(conn)) == 8
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        conn.close()


def test_seed_demo_baseline_and_source_immutability(tmp_path: Path) -> None:
    settings = load_settings()
    datasets_dir = settings.resolved_datasets_dir
    raw_dir = datasets_dir / "coffee_001" / "raw"
    before_hashes = {
        name: file_sha256(raw_dir / name)
        for name in ("pos_orders.csv", "bank_statement.csv", "settlement.csv")
    }

    db_file = tmp_path / "demo.sqlite"
    result = seed_demo_database(
        db_file,
        datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    assert result["seeded"] is True
    assert result["raw_hashes"] == before_hashes

    # Raw files remain strictly untouched
    after_hashes = {
        name: file_sha256(raw_dir / name)
        for name in ("pos_orders.csv", "bank_statement.csv", "settlement.csv")
    }
    assert after_hashes == before_hashes

    conn = get_connection(db_file)
    try:
        identity = get_db_identity(conn)
        assert identity["data_version"] == 1
        assert identity["schema_version"] == "domain-0001"

        branches = [
            r["branch_id"] for r in conn.execute("SELECT branch_id FROM branches ORDER BY 1")
        ]
        assert branches == ["A", "B", "C"]

        orders_a = conn.execute(
            "SELECT order_id, amount_vnd, payment_status "
            "FROM orders WHERE branch_id = 'A' ORDER BY 1"
        ).fetchall()
        assert [(r["order_id"], r["amount_vnd"], r["payment_status"]) for r in orders_a] == [
            ("A101", 250_000, "Pending"),
            ("A102", 200_000, "Pending"),
            ("A103", 150_000, "Pending"),
            ("A104", 200_000, "Pending"),
        ]

        # P100 is deduplicated into 1 canonical payment linked to 2 immutable raw rows
        p100 = conn.execute(
            "SELECT amount_vnd, effective_status FROM payments WHERE payment_id = 'P100'"
        ).fetchone()
        assert p100["amount_vnd"] == 600_000
        assert p100["effective_status"] == "Confirmed"
        p100_links = conn.execute(
            "SELECT COUNT(*) FROM payment_source_links WHERE payment_id = 'P100'"
        ).fetchone()[0]
        assert p100_links == 2

        # Zero initial allocations
        alloc_count = conn.execute("SELECT COUNT(*) FROM payment_allocations").fetchone()[0]
        assert alloc_count == 0

        # Raw source_records are immutable (UPDATE and DELETE blocked by SQLite trigger)
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            conn.execute("UPDATE source_records SET raw_payload_json = '{}' WHERE row_number = 2")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            conn.execute("DELETE FROM source_records WHERE row_number = 2")
    finally:
        conn.close()


def test_readonly_snapshot_isolates_mutations_from_original_db(tmp_path: Path) -> None:
    settings = load_settings()
    db_file = tmp_path / "demo_snap.sqlite"
    seed_demo_database(
        db_file,
        settings.resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    original_hash = file_sha256(db_file)

    snap = create_readonly_snapshot(db_file)
    try:
        snap.execute("UPDATE orders SET payment_status = 'Paid' WHERE order_id = 'A101'")
        snap.commit()
        assert (
            snap.execute("SELECT payment_status FROM orders WHERE order_id = 'A101'").fetchone()[0]
            == "Paid"
        )
    finally:
        snap.close()

    assert file_sha256(db_file) == original_hash
    with get_connection(db_file, read_only=True) as check_conn:
        assert (
            check_conn.execute(
                "SELECT payment_status FROM orders WHERE order_id = 'A101'"
            ).fetchone()[0]
            == "Pending"
        )


def test_reset_refuses_path_outside_allowed_root(tmp_path: Path) -> None:
    settings = load_settings()
    outside = tmp_path / "outside.sqlite"
    allowed = tmp_path / "var_only"
    allowed.mkdir()
    with pytest.raises(ValueError, match="outside allowed demo root"):
        seed_demo_database(
            outside,
            settings.resolved_datasets_dir,
            reset=True,
            allowed_reset_root=allowed,
        )


def test_three_schema_variant_fixtures_exist_with_distinct_headers() -> None:
    settings = load_settings()
    datasets = settings.resolved_datasets_dir
    variant_dirs = [
        datasets / "coffee_001",
        datasets / "minimart_001",
        datasets / "schema_variant_003",
    ]
    order_header_sets: list[tuple[str, ...]] = []
    for variant in variant_dirs:
        mapping_path = variant / "mapping.yaml"
        assert mapping_path.exists(), f"missing mapping.yaml in {variant}"
        mapping = yaml.safe_load(mapping_path.read_text(encoding="utf-8"))
        assert mapping["status"] == "confirmed"
        for filename, cfg in mapping["sources"].items():
            raw_file = variant / "raw" / filename
            assert raw_file.exists(), f"missing raw file {raw_file}"
            header = tuple(raw_file.read_text(encoding="utf-8").splitlines()[0].split(","))
            if cfg["entity"] == "orders":
                order_header_sets.append(header)
            for mapped_col in cfg["columns"].values():
                assert mapped_col in header

    # All 3 schema variants use genuinely different column headers
    assert len(set(order_header_sets)) == 3
