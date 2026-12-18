import csv
import hashlib
import io
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
import yaml
from openpyxl import Workbook

from dataguard.api.schemas import ConfirmMappingRequest
from dataguard.core.policy_model import Principal, Role
from dataguard.data_engine import import_service
from dataguard.data_engine.import_service import ImportConflict, materialize_import, register_import
from dataguard.data_engine.mapping import MappingError
from dataguard.data_engine.mapping_store import confirm_mapping
from dataguard.data_engine.normalize import NormalizationError
from dataguard.db.connection import get_connection
from dataguard.db.migrations import apply_migrations

FIXTURE = Path(__file__).resolve().parents[3] / "datasets/coffee_001"
BANK = (FIXTURE / "raw/bank_statement.csv").read_bytes()
SCOPE = frozenset("ABC")
ADMIN = Principal(
    user_id="admin",
    tenant_id="tenant",
    roles=[Role.ADMIN],
    branch_ids=sorted(SCOPE),
    permission_version=1,
)


@pytest.fixture
def db(tmp_path):
    with closing(get_connection(tmp_path / "db.sqlite")) as conn:
        apply_migrations(conn)
        with conn:
            conn.executemany(
                "INSERT INTO branches VALUES (?, 'tenant','demo','now')", [(b,) for b in SCOPE]
            )
            conn.execute("INSERT INTO system_state (id,db_id,updated_at) VALUES (1,'demo','now')")
        yield conn


def register(conn, filename="bank.csv", data=BANK):
    return register_import(conn, ADMIN, filename, data, "csv", verified_branches=SCOPE)


def confirm(conn, import_id, filename="bank_statement.csv"):
    fixture = yaml.safe_load((FIXTURE / "mapping.yaml").read_text(encoding="utf-8"))
    source = fixture["sources"][filename]
    return confirm_mapping(
        conn,
        import_id,
        ADMIN,
        ConfirmMappingRequest(
            source_version=1,
            schema_variant=fixture["schema_variant"],
            entity=source["entity"],
            column_mapping=source["columns"],
        ),
    )


def test_repeat_and_cross_file_duplicates(db):
    first = register(db)
    assert first.created
    assert register(db).created is False
    key = first.import_id
    with pytest.raises(MappingError):
        materialize_import(db, ADMIN, key, BANK, "csv")
    confirm(db, key)
    result = materialize_import(db, ADMIN, key, BANK, "csv")
    assert (result.source_records, result.payment_links, result.replayed) == (5, 5, False)
    assert materialize_import(db, ADMIN, key, BANK, "csv").replayed
    p100 = db.execute("SELECT * FROM payments WHERE provider_txn_id='TXN-BANK-P100'").fetchone()
    assert p100["amount_vnd"] == 600000
    refs = db.execute(
        """SELECT r.* FROM source_records r JOIN payment_source_links l
        USING(source_record_id) WHERE l.payment_id=? ORDER BY row_number""",
        (p100["payment_id"],),
    ).fetchall()
    assert [r["row_number"] for r in refs] == [2, 3]
    assert all(r["source_hash"] == hashlib.sha256(BANK).hexdigest() for r in refs)
    assert refs[0]["raw_payload_json"] != refs[1]["raw_payload_json"]
    assert json.loads(refs[0]["normalized_json"])["occurred_at"].endswith("+00:00")
    other = register(db, "another-export.csv")
    confirm(db, other.import_id)
    materialize_import(db, ADMIN, other.import_id, BANK, "csv")
    assert db.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 4
    assert db.execute("SELECT COUNT(*) FROM payment_source_links").fetchone()[0] == 10


@pytest.mark.parametrize("within_file", [True, False])
def test_payment_conflict_rolls_back(db, within_file):
    if not within_file:
        key = register(db).import_id
        confirm(db, key)
        materialize_import(db, ADMIN, key, BANK, "csv")
    changed = BANK.replace(b"600000", b"600001", 1 if within_file else 2)
    key = register(db, "conflict.csv", changed).import_id
    confirm(db, key)
    with pytest.raises(ImportConflict, match="provider transaction"):
        materialize_import(db, ADMIN, key, changed, "csv")
    assert (
        db.execute("SELECT count(*) FROM source_records WHERE import_id=?", (key,)).fetchone()[0]
        == 0
    )
    assert not db.execute("SELECT 1 FROM import_receipts WHERE import_id=?", (key,)).fetchone()


def test_scope_source_and_remapping(db):
    key = register(db).import_id
    saved = confirm(db, key)
    with pytest.raises(MappingError):
        materialize_import(db, ADMIN.model_copy(update={"branch_ids": ["A"]}), key, BANK, "csv")
    with pytest.raises(ImportConflict):
        materialize_import(db, ADMIN, key, BANK.replace(b"600000", b"123456"), "csv")
    materialize_import(db, ADMIN, key, BANK, "csv")
    confirm_mapping(db, key, ADMIN, saved.mapping.model_copy(update={"schema_variant": "revised"}))
    with pytest.raises(ImportConflict, match="already processed"):
        materialize_import(db, ADMIN, key, BANK, "csv")


def test_invalid_rows_and_injected_write_failure(db):
    changed = BANK.replace(b",C,", b",D,")
    key = register(db, data=changed).import_id
    confirm(db, key)
    with pytest.raises(NormalizationError):
        materialize_import(db, ADMIN, key, changed, "csv")
    key = register(db).import_id
    confirm(db, key)
    db.execute("""CREATE TEMP TRIGGER test_failure BEFORE INSERT ON import_receipts
                  BEGIN SELECT RAISE(ABORT,'controlled test failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="controlled test failure"):
        materialize_import(db, ADMIN, key, BANK, "csv")
    for table in ("source_records", "payments", "payment_source_links", "import_receipts"):
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_concurrent_materialize(db):
    key = register(db).import_id
    confirm(db, key)
    path = db.execute("PRAGMA database_list").fetchone()["file"]

    def run():
        with closing(get_connection(path)) as conn:
            return materialize_import(conn, ADMIN, key, BANK, "csv").replayed

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(run) for _ in range(2)]
        assert sorted(task.result() for task in results) == [False, True]


@pytest.mark.parametrize("filename", ["pos_orders.csv", "settlement.csv"])
def test_other_entities_staged(db, filename):
    data = (FIXTURE / "raw" / filename).read_bytes()
    key = register(db, filename, data).import_id
    confirm(db, key, filename)
    result = materialize_import(db, ADMIN, key, data, "csv")
    assert result.source_records == len(data.splitlines()) - 1
    assert result.payment_links == 0
    if filename == "pos_orders.csv":
        assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == result.source_records
        assert (
            db.execute(
                """SELECT count(*) FROM evidence_edges
                   WHERE edge_type = 'REPRESENTS' AND to_node_id = 'A101'"""
            ).fetchone()[0]
            == 1
        )


def test_reimport_order_keeps_current_status_and_rejects_conflicting_amount(db):
    data = (FIXTURE / "raw" / "pos_orders.csv").read_bytes()
    for name in ("orders.csv", "orders-again.csv"):
        key = register(db, name, data).import_id
        confirm(db, key, "pos_orders.csv")
        materialize_import(db, ADMIN, key, data, "csv")
        if name == "orders.csv":
            with db:
                db.execute("UPDATE orders SET payment_status = 'Paid' WHERE order_id = 'A101'")
    stored = db.execute(
        "SELECT amount_vnd, payment_status FROM orders WHERE order_id = 'A101'"
    ).fetchone()
    assert stored["payment_status"] == "Paid"
    amount = str(stored["amount_vnd"]).encode()
    changed = data.replace(amount, str(stored["amount_vnd"] + 1).encode(), 1)
    key = register(db, "orders-conflict.csv", changed).import_id
    confirm(db, key, "pos_orders.csv")
    with pytest.raises(ImportConflict, match="conflicting order"):
        materialize_import(db, ADMIN, key, changed, "csv")
    assert db.execute(
        "SELECT count(*) FROM source_records WHERE import_id=?", (key,)
    ).fetchone()[0] == 0


def test_replaying_a_legacy_receipt_materializes_missing_order_and_provenance(db, monkeypatch):
    data = (FIXTURE / "raw" / "pos_orders.csv").read_bytes()
    key = register(db, "legacy-orders.csv", data).import_id
    confirm(db, key, "pos_orders.csv")
    with monkeypatch.context() as legacy:
        legacy.setattr(import_service, "_link_order", lambda *_args: None)
        legacy.setattr(import_service, "record_edges", lambda *_args: 0)
        materialize_import(db, ADMIN, key, data, "csv")
    assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 0

    restored = materialize_import(db, ADMIN, key, data, "csv")
    assert restored.replayed
    assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == restored.source_records
    version = db.execute("SELECT data_version FROM system_state").fetchone()[0]
    assert materialize_import(db, ADMIN, key, data, "csv").replayed
    assert db.execute("SELECT data_version FROM system_state").fetchone()[0] == version


@pytest.mark.parametrize("kind", ["xlsx", "sqlite"])
def test_selected_table_and_original_locator(db, kind):
    with (FIXTURE / "raw/pos_orders.csv").open(encoding="utf-8", newline="") as stream:
        header, row, *_ = csv.reader(stream)
    if kind == "xlsx":
        book = Workbook()
        book.active.title = "Summary"
        book.active.append(["unused"])
        sheet = book.create_sheet("Orders")
        sheet.append(header)
        sheet.append(row)
        buf = io.BytesIO()
        book.save(buf)
        book.close()
        data = buf.getvalue()
    else:
        with closing(sqlite3.connect(":memory:")) as source:
            source.execute("CREATE TABLE Orders (" + ", ".join(header) + ")")
            source.execute("INSERT INTO Orders VALUES (?,?,?,?,?,?)", row)
            data = source.serialize()
    key = register_import(
        db,
        ADMIN,
        "orders." + kind,
        data,
        kind,
        table_name="Orders",
        verified_branches=frozenset({"A"}),
    ).import_id
    confirm(db, key, "pos_orders.csv")
    assert materialize_import(db, ADMIN, key, data, kind).source_records == 1
    record = db.execute("SELECT * FROM source_records WHERE import_id=?", (key,)).fetchone()
    assert record["sheet_name"] == "Orders"
    assert record["source_hash"] == hashlib.sha256(data).hexdigest()
    if kind == "xlsx":
        assert (record["row_number"], record["record_pk"]) == (2, None)
    else:
        assert record["record_pk"] == "1"
