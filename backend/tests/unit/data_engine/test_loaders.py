"""Loaders: CSV/XLSX/SQLite bytes -> text rows with positions and a raw sha256."""

from __future__ import annotations

import hashlib
import io
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import openpyxl
import pytest
import yaml

from dataguard.core.settings import load_settings
from dataguard.data_engine.loaders import (
    LoaderLimits,
    LoadErrorCode,
    SourceLoadError,
    load_source,
    load_source_file,
    resolve_within,
)


def _xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    book = openpyxl.Workbook()
    book.remove(book.active)
    for title, rows in sheets.items():
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _sqlite(tmp_path: Path, *statements: str) -> bytes:
    path = tmp_path / "src.sqlite"
    with closing(sqlite3.connect(path)) as conn:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    return path.read_bytes()


def _code(data: bytes, source_type, **kwargs) -> LoadErrorCode:
    with pytest.raises(SourceLoadError) as info:
        load_source(data, source_type, **kwargs)
    return info.value.code


def test_csv_rows_are_text_with_positions_and_raw_hash() -> None:
    data = "﻿id,amount,note\n001,250000,\n\n002,200000,x\n".encode()
    source = load_source(data, "csv")
    table = source.tables[0]
    assert source.sha256 == hashlib.sha256(data).hexdigest()
    assert (source.encoding, source.delimiter, source.row_count) == ("utf-8-sig", ",", 2)
    assert table.columns == ("id", "amount", "note")
    assert [(r.row_number, r.values) for r in table.rows] == [
        (2, {"id": "001", "amount": "250000", "note": ""}),
        (4, {"id": "002", "amount": "200000", "note": "x"}),
    ]
    assert table.skipped_blank_rows == (3,)


def test_csv_detects_semicolon_utf16_title_rows_and_trailing_commas() -> None:
    data = "Sao ke thang 12\nma;so_tien;\nM1;600000;\n".encode("utf-16")
    source = load_source(data, "csv", header_row=2)
    assert (source.encoding, source.delimiter) == ("utf-16", ";")
    assert source.tables[0].columns == ("ma", "so_tien")
    assert source.tables[0].rows[0].row_number == 3


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"  \n", LoadErrorCode.EMPTY_SOURCE),
        (b"a,\n1,2\n", LoadErrorCode.MISSING_HEADER),
        (b"a,a\n1,2\n", LoadErrorCode.DUPLICATE_HEADER),
        (b"a,b\n1,2\n3\n", LoadErrorCode.ROW_WIDTH_MISMATCH),
        (b"a,b\n\"1,2\n", LoadErrorCode.MALFORMED),
        (b"a,b\n\xff\xfe1,2\n", LoadErrorCode.ENCODING_ERROR),
        (b"a,b\n1,\x002\n", LoadErrorCode.TYPE_MISMATCH),
        (b"PK\x03\x04rest", LoadErrorCode.TYPE_MISMATCH),
    ],
)
def test_csv_rejects_broken_files(data: bytes, code: LoadErrorCode) -> None:
    assert _code(data, "csv") == code


def test_nfc_equivalent_headers_count_as_duplicates() -> None:
    composed, decomposed = "Mã", "Mã"
    data = f"{composed},{decomposed}\n1,2\n".encode()
    assert _code(data, "csv") == LoadErrorCode.DUPLICATE_HEADER


def test_errors_report_row_without_echoing_cell_values() -> None:
    with pytest.raises(SourceLoadError) as info:
        load_source(b"a,b\n1,2\nsecret-memo\n", "csv")
    assert info.value.row == 3
    assert "secret-memo" not in str(info.value)


def test_limits_are_enforced() -> None:
    small = LoaderLimits(max_bytes=10, max_rows=1, max_columns=1)
    assert _code(b"a,b\n" + b"1,2\n" * 5, "csv", limits=small) == LoadErrorCode.FILE_TOO_LARGE
    one_row = LoaderLimits(max_rows=1)
    assert _code(b"a\n1\n2\n", "csv", limits=one_row) == LoadErrorCode.TOO_MANY_ROWS
    wide = LoaderLimits(max_columns=1)
    assert _code(b"a,b\n1,2\n", "csv", limits=wide) == LoadErrorCode.TOO_MANY_COLUMNS


def test_xlsx_reads_every_sheet_as_text_with_sheet_rows() -> None:
    data = _xlsx(
        {
            "Orders": [
                ["Bao cao don hang"],
                [None, "order_id", "amount", "paid_at"],
                [None, "A101", 250000, datetime(2026, 12, 9, 9, 15)],
                [],
                [None, "A102", 2.5, None],
            ],
            "Empty": [],
        }
    )
    source = load_source(data, "xlsx", header_row=2)
    assert [t.name for t in source.tables] == ["Orders"]
    table = source.tables[0]
    assert table.columns == ("order_id", "amount", "paid_at")
    assert [(r.row_number, r.values) for r in table.rows] == [
        (3, {"order_id": "A101", "amount": "250000", "paid_at": "2026-12-09T09:15:00"}),
        (5, {"order_id": "A102", "amount": "2.5", "paid_at": ""}),
    ]
    assert table.skipped_blank_rows == (4,)


def test_xlsx_rejects_corrupt_and_wrong_type() -> None:
    assert _code(b"PK\x03\x04not-a-real-zip", "xlsx") == LoadErrorCode.MALFORMED
    assert _code(b"a,b\n1,2\n", "xlsx") == LoadErrorCode.TYPE_MISMATCH
    assert _code(_xlsx({"S": [["amount", "amount"], [1, 2]]}), "xlsx") == (
        LoadErrorCode.DUPLICATE_HEADER
    )


def test_sqlite_reads_tables_from_bytes_with_rowid(tmp_path: Path) -> None:
    data = _sqlite(
        tmp_path,
        "CREATE TABLE payments (txn TEXT, amount INTEGER, note TEXT)",
        "INSERT INTO payments VALUES ('P100', 600000, NULL), ('P101', 200000, 'A104')",
        "CREATE VIEW v AS SELECT * FROM payments",
    )
    source = load_source(data, "sqlite")
    assert [t.name for t in source.tables] == ["payments"]
    rows = source.tables[0].rows
    assert [(r.row_number, r.record_pk, r.values) for r in rows] == [
        (1, "1", {"txn": "P100", "amount": "600000", "note": ""}),
        (2, "2", {"txn": "P101", "amount": "200000", "note": "A104"}),
    ]


def test_sqlite_rejects_blobs_empty_db_and_wrong_type(tmp_path: Path) -> None:
    blob = _sqlite(tmp_path, "CREATE TABLE t (b BLOB)", "INSERT INTO t VALUES (x'00ff')")
    assert _code(blob, "sqlite") == LoadErrorCode.UNSUPPORTED_CELL
    (tmp_path / "src.sqlite").unlink()
    empty = _sqlite(tmp_path, "CREATE VIEW v AS SELECT 1 AS x")
    assert _code(empty, "sqlite") == LoadErrorCode.EMPTY_SOURCE
    assert _code(b"a,b\n1,2\n", "sqlite") == LoadErrorCode.TYPE_MISMATCH


def test_resolve_within_blocks_escapes(tmp_path: Path) -> None:
    assert resolve_within(tmp_path, "a/b.csv") == (tmp_path / "a" / "b.csv").resolve()
    with pytest.raises(SourceLoadError) as info:
        resolve_within(tmp_path, "../outside.csv")
    assert info.value.code == LoadErrorCode.PATH_NOT_ALLOWED


@pytest.mark.parametrize("variant", ["coffee_001", "minimart_001", "schema_variant_003"])
def test_dataset_variants_load_and_match_mapping_headers(variant: str) -> None:
    datasets = load_settings().resolved_datasets_dir
    mapping = yaml.safe_load((datasets / variant / "mapping.yaml").read_text(encoding="utf-8"))
    for filename, spec in mapping["sources"].items():
        relative = Path(variant) / "raw" / filename
        before = hashlib.sha256((datasets / relative).read_bytes()).hexdigest()
        source = load_source_file(relative, "csv", root=datasets)
        assert source.sha256 == before
        assert hashlib.sha256((datasets / relative).read_bytes()).hexdigest() == before
        assert source.row_count > 0
        assert set(spec["columns"].values()) <= set(source.tables[0].columns)


def test_xlsx_expanded_size_and_entry_count_are_capped() -> None:
    data = _xlsx({"S": [["a"], ["1"]]})
    assert _code(data, "xlsx", limits=LoaderLimits(max_uncompressed_bytes=500)) == (
        LoadErrorCode.FILE_TOO_LARGE
    )
    assert _code(data, "xlsx", limits=LoaderLimits(max_zip_entries=2)) == (
        LoadErrorCode.FILE_TOO_LARGE
    )


def test_xlsx_warnings_cover_hidden_merged_formula_and_margins() -> None:
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Data"
    sheet.append([None, "order_id", "amount", "total"])
    sheet.append([None, "secret-A101", 250000, "=C2*2"])
    sheet.append([None, "A102", 200000, 400000])
    sheet.merge_cells("B3:B3")
    sheet.merge_cells("C4:D4")
    hidden = book.create_sheet("Old")
    hidden.append(["x"])
    hidden.append(["1"])
    hidden.sheet_state = "hidden"
    buffer = io.BytesIO()
    book.save(buffer)

    source = load_source(buffer.getvalue(), "xlsx")
    assert source.warnings == (
        "sheet 'Data': 2 merged range(s); only the first cell keeps a value",
        "sheet 'Data': 1 formula cell(s) without a saved value read as blank",
        "sheet 'Old' is hidden; it was still read",
        "table 'Data': 1 empty column(s) ignored",
        "table 'Data': 1 blank row(s) skipped",
    )
    assert source.tables[0].rows[0].values["total"] == ""
    assert not any("secret" in w or "250000" in w for w in source.warnings)


def test_csv_warns_about_ignored_columns_and_blank_rows() -> None:
    source = load_source(b"a,b,\n1,2,\n\n3,4,\n", "csv")
    assert source.warnings == (
        "file: 1 empty column(s) ignored",
        "file: 1 blank row(s) skipped",
    )
    assert load_source(b"a,b\n1,2\n", "csv").warnings == ()


def test_sqlite_without_rowid_uses_primary_key(tmp_path: Path) -> None:
    data = _sqlite(
        tmp_path,
        "CREATE TABLE alloc (stl TEXT, ord TEXT, amount INTEGER, PRIMARY KEY (stl, ord))"
        " WITHOUT ROWID",
        "INSERT INTO alloc VALUES ('BK-2', 'M102', 200000), ('BK-1', 'M101', 250000)",
        "CREATE TABLE refs (code TEXT PRIMARY KEY, note TEXT) WITHOUT ROWID",
        "INSERT INTO refs VALUES ('R1', 'x')",
    )
    source = load_source(data, "sqlite")
    alloc, refs = source.tables
    assert alloc.columns == ("stl", "ord", "amount")
    assert [(r.row_number, r.record_pk, r.values["amount"]) for r in alloc.rows] == [
        (1, '["BK-1", "M101"]', "250000"),
        (2, '["BK-2", "M102"]', "200000"),
    ]
    assert [(r.record_pk, r.values) for r in refs.rows] == [("R1", {"code": "R1", "note": "x"})]
