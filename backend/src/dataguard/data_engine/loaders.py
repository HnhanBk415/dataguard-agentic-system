"""Read raw tables from CSV, XLSX and SQLite source bytes.

Loaders only read. Every cell comes back as text (type conversion belongs to
normalize.py), every row keeps its position for provenance, and the sha256 of
the original bytes is recorded. File content is untrusted data: nothing here
interprets it, and error messages never echo cell values.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import unicodedata
import zipfile
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

SourceType = Literal["csv", "xlsx", "sqlite"]

_XLSX_MAGIC = b"PK\x03\x04"
_SQLITE_MAGIC = b"SQLite format 3\x00"
_DELIMITERS = (",", ";", "\t", "|")
_HEADER_SCAN = 30  # rows searched for column names
_NOT_A_NAME = re.compile(r"[\d\s.,:/+\-T%đĐ₫]+")


class LoadErrorCode(StrEnum):
    PATH_NOT_ALLOWED = "PATH_NOT_ALLOWED"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    EMPTY_SOURCE = "EMPTY_SOURCE"
    TYPE_MISMATCH = "TYPE_MISMATCH"
    ENCODING_ERROR = "ENCODING_ERROR"
    MALFORMED = "MALFORMED"
    MISSING_HEADER = "MISSING_HEADER"
    DUPLICATE_HEADER = "DUPLICATE_HEADER"
    ROW_WIDTH_MISMATCH = "ROW_WIDTH_MISMATCH"
    TOO_MANY_ROWS = "TOO_MANY_ROWS"
    TOO_MANY_COLUMNS = "TOO_MANY_COLUMNS"
    UNSUPPORTED_CELL = "UNSUPPORTED_CELL"


class SourceLoadError(ValueError):
    """A source that cannot be read safely. The whole file is rejected."""

    def __init__(
        self, code: LoadErrorCode, message: str, *, table: str | None = None, row: int | None = None
    ) -> None:
        self.code, self.table, self.row = code, table, row
        where = "".join([f" [table {table!r}]" if table else "", f" [row {row}]" if row else ""])
        super().__init__(f"{code.value}: {message}{where}")


@dataclass(frozen=True)
class LoaderLimits:
    max_bytes: int = 20 * 1024 * 1024
    max_rows: int = 200_000
    max_columns: int = 200
    # XLSX is a zip: cap what it expands to, not only the upload size (zip-bomb guard).
    max_uncompressed_bytes: int = 100 * 1024 * 1024
    max_zip_entries: int = 2_000


@dataclass(frozen=True, slots=True)
class RawRow:
    row_number: int  # 1-based row in the sheet/file (header row included); ordinal for SQLite
    values: dict[str, str]
    record_pk: str | None = None  # SQLite rowid, or primary key for WITHOUT ROWID tables


@dataclass(frozen=True)
class LoadedTable:
    name: str | None  # sheet or table name; None for CSV
    columns: tuple[str, ...]
    rows: tuple[RawRow, ...]
    skipped_blank_rows: tuple[int, ...] = ()
    dropped_columns: int = 0  # columns empty in the header and every row
    header_row: int = 1


@dataclass(frozen=True)
class LoadedSource:
    source_type: SourceType
    sha256: str
    size_bytes: int
    tables: tuple[LoadedTable, ...]
    encoding: str | None = None
    delimiter: str | None = None
    # Non-fatal findings for the uploader. Never contain cell values.
    warnings: tuple[str, ...] = ()

    @property
    def row_count(self) -> int:
        return sum(len(t.rows) for t in self.tables)


def resolve_within(root: Path, relative: str | Path) -> Path:
    """Resolve `relative` under `root`; reject anything that escapes it."""
    base = root.resolve()
    candidate = (base / relative).resolve()
    if not candidate.is_relative_to(base):
        raise SourceLoadError(LoadErrorCode.PATH_NOT_ALLOWED, "path escapes the allowed root")
    return candidate


def load_source_file(
    path: str | Path, source_type: SourceType, *, root: Path, **kwargs: Any
) -> LoadedSource:
    """Read a file under `root` (e.g. datasets/) and load it. The file is never modified."""
    resolved = resolve_within(root, path)
    limits: LoaderLimits = kwargs.get("limits", LoaderLimits())
    if resolved.stat().st_size > limits.max_bytes:
        raise SourceLoadError(LoadErrorCode.FILE_TOO_LARGE, f"limit is {limits.max_bytes} bytes")
    return load_source(resolved.read_bytes(), source_type, **kwargs)


def load_source(
    data: bytes,
    source_type: SourceType,
    *,
    header_row: int | None = None,
    table_name: str | None = None,
    delimiter: str | None = None,
    limits: LoaderLimits = LoaderLimits(),
) -> LoadedSource:
    """Load uploaded bytes. Without `header_row`, title rows above the column names (CSV/XLSX)
    are recognized and skipped. `table_name` reads only that sheet or table."""
    if len(data) > limits.max_bytes:
        raise SourceLoadError(LoadErrorCode.FILE_TOO_LARGE, f"limit is {limits.max_bytes} bytes")
    if not data.strip():
        raise SourceLoadError(LoadErrorCode.EMPTY_SOURCE, "file is empty")
    _check_magic(data, source_type)
    digest = hashlib.sha256(data).hexdigest()
    if source_type == "csv":
        text, encoding = _decode(data)
        table, sep = _load_csv(text, header_row, delimiter, limits)
        return LoadedSource(
            "csv", digest, len(data), (table,), encoding, sep, _table_warnings((table,))
        )
    notes: list[str] = []
    if source_type == "xlsx":
        tables = _load_xlsx(data, header_row, table_name, limits, notes)
    else:
        tables = _load_sqlite(data, table_name, limits)
    if not tables:
        raise SourceLoadError(LoadErrorCode.EMPTY_SOURCE, "no table with a header row")
    if sum(len(t.rows) for t in tables) > limits.max_rows:
        raise SourceLoadError(LoadErrorCode.TOO_MANY_ROWS, f"limit is {limits.max_rows} rows")
    warnings = (*notes, *_table_warnings(tables))
    return LoadedSource(source_type, digest, len(data), tables, warnings=warnings)


def _where(table: LoadedTable) -> str:
    return f"table {table.name!r}" if table.name is not None else "file"


def _table_warnings(tables: tuple[LoadedTable, ...]) -> tuple[str, ...]:
    warnings = []
    for table in tables:
        if table.dropped_columns:
            warnings.append(f"{_where(table)}: {table.dropped_columns} empty column(s) ignored")
        if table.skipped_blank_rows:
            warnings.append(
                f"{_where(table)}: {len(table.skipped_blank_rows)} blank row(s) skipped"
            )
    return tuple(warnings)


def _check_magic(data: bytes, source_type: SourceType) -> None:
    is_xlsx, is_sqlite = data.startswith(_XLSX_MAGIC), data.startswith(_SQLITE_MAGIC)
    wrong = {
        "csv": is_xlsx or is_sqlite,
        "xlsx": not is_xlsx,
        "sqlite": not is_sqlite,
    }[source_type]
    if wrong:
        raise SourceLoadError(LoadErrorCode.TYPE_MISMATCH, f"content is not a {source_type} file")


def _decode(data: bytes) -> tuple[str, str]:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    elif data.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    else:
        encoding = "utf-8"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as exc:
        raise SourceLoadError(
            LoadErrorCode.ENCODING_ERROR, f"not valid {encoding} at byte {exc.start}"
        ) from None
    if "\x00" in text:
        raise SourceLoadError(LoadErrorCode.TYPE_MISMATCH, "binary content in a csv file")
    return text, encoding


def _load_csv(
    text: str, header_row: int | None, delimiter: str | None, limits: LoaderLimits
) -> tuple[LoadedTable, str]:
    lines = text.splitlines()
    wanted = header_row or 1
    header_line = lines[wanted - 1] if len(lines) >= wanted else ""
    sep = delimiter or max(_DELIMITERS, key=lambda d: (header_line.count(d), d == ","))
    grid = _csv_grid(text, sep, limits)
    if header_row is None:
        found = _find_header(grid)
        # A title line says nothing about the delimiter: try the others on the whole file.
        for other in () if found or delimiter else _DELIMITERS:
            try:
                candidate = _csv_grid(text, other, limits)
            except SourceLoadError:
                continue
            found = _find_header(candidate)
            if found:
                sep, grid = other, candidate
                break
        wanted = found or 1
    return _build_table(None, grid, wanted, limits, check_width=True), sep


def _csv_grid(text: str, sep: str, limits: LoaderLimits) -> list[list[str]]:
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=sep, strict=True)
    grid: list[list[str]] = []
    try:
        for cells in reader:
            if len(grid) > limits.max_rows + _HEADER_SCAN:
                raise SourceLoadError(LoadErrorCode.TOO_MANY_ROWS, f"limit is {limits.max_rows}")
            grid.append(cells)
    except csv.Error as exc:
        raise SourceLoadError(
            LoadErrorCode.MALFORMED, "invalid csv quoting", row=reader.line_num
        ) from exc
    return grid


def _find_header(grid: list[list[str]]) -> int | None:
    """1-based row of the column names, or None when no row clearly is one.

    Row 1 wins whenever it names every used column. A later row must also look like names,
    not data, and have only short title lines above it.
    """
    below: set[int] = set()
    used = [{i for i, cell in enumerate(row) if cell.strip()} for row in grid[:_HEADER_SCAN]]
    for row in grid[_HEADER_SCAN:]:
        below.update(i for i, cell in enumerate(row) if cell.strip())
    complete = []
    for filled in reversed(used):
        complete.append(len(filled) >= 2 and below <= filled)
        below |= filled
    complete.reverse()
    for n, (row, filled) in enumerate(zip(grid, used, strict=False)):
        if not complete[n]:
            continue
        if n == 0:
            return 1
        names = [row[i].strip() for i in filled]
        if (
            n + 1 < len(grid)
            and len(set(names)) == len(names)
            and not any(_NOT_A_NAME.fullmatch(name) for name in names)
            and all(len(title) <= 1 or 2 * len(title) < len(filled) for title in used[:n])
        ):
            return n + 1
    return None


def _check_zip(data: bytes, limits: LoaderLimits) -> None:
    # zipfile stops reading an entry at its declared size, so the declared sizes bound
    # what openpyxl can inflate.
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise SourceLoadError(LoadErrorCode.MALFORMED, "unreadable xlsx workbook") from exc
    if len(entries) > limits.max_zip_entries:
        raise SourceLoadError(LoadErrorCode.FILE_TOO_LARGE, "too many parts in xlsx workbook")
    if sum(entry.file_size for entry in entries) > limits.max_uncompressed_bytes:
        raise SourceLoadError(
            LoadErrorCode.FILE_TOO_LARGE,
            f"uncompressed workbook exceeds {limits.max_uncompressed_bytes} bytes",
        )


def _load_xlsx(
    data: bytes,
    header_row: int | None,
    table_name: str | None,
    limits: LoaderLimits,
    notes: list[str],
) -> tuple[LoadedTable, ...]:
    from openpyxl import load_workbook  # heavy import, only when an xlsx arrives

    _check_zip(data, limits)
    try:
        book = load_workbook(io.BytesIO(data), data_only=True)
        formulas = load_workbook(io.BytesIO(data), data_only=False)
    except (zipfile.BadZipFile, KeyError, OSError, ValueError) as exc:
        raise SourceLoadError(LoadErrorCode.MALFORMED, "unreadable xlsx workbook") from exc
    tables = []
    unreadable: SourceLoadError | None = None
    for sheet, source in zip(book.worksheets, formulas.worksheets, strict=True):
        if table_name is not None and sheet.title != table_name:
            continue
        where = f"sheet {sheet.title!r}"
        if sheet.max_column > limits.max_columns:
            raise SourceLoadError(LoadErrorCode.TOO_MANY_COLUMNS, "too wide", table=sheet.title)
        if sheet.max_row > limits.max_rows + _HEADER_SCAN:
            raise SourceLoadError(LoadErrorCode.TOO_MANY_ROWS, "too long", table=sheet.title)
        grid, uncached = [], 0
        rows = zip(
            sheet.iter_rows(values_only=True), source.iter_rows(values_only=True), strict=True
        )
        for n, (values, raw) in enumerate(rows, start=1):
            grid.append([_cell_text(v, sheet.title, n) for v in values])
            uncached += sum(
                v is None and isinstance(f, str) and f.startswith("=")
                for v, f in zip(values, raw, strict=False)
            )
        if not any(any(c.strip() for c in r) for r in grid):  # skip fully empty sheets
            continue
        try:
            header = header_row or _find_header(grid) or 1
            table = _build_table(sheet.title, grid, header, limits, check_width=False)
        except SourceLoadError as exc:
            # A notes or chart sheet must not hide the data sheet next to it.
            if header_row is not None or exc.code not in (
                LoadErrorCode.MISSING_HEADER,
                LoadErrorCode.DUPLICATE_HEADER,
            ):
                raise
            unreadable = unreadable or exc
            notes.append(f"{where} skipped: no usable row of column names")
            continue
        if sheet.sheet_state != "visible":
            notes.append(f"{where} is hidden; it was still read")
        if sheet.merged_cells.ranges:
            count = len(sheet.merged_cells.ranges)
            notes.append(f"{where}: {count} merged range(s); only the first cell keeps a value")
        if uncached:
            notes.append(f"{where}: {uncached} formula cell(s) without a saved value read as blank")
        tables.append(table)
    if not tables and unreadable is not None:
        raise unreadable
    return tuple(tables)


def _load_sqlite(
    data: bytes, table_name: str | None, limits: LoaderLimits
) -> tuple[LoadedTable, ...]:
    tables = []
    with closing(sqlite3.connect(":memory:")) as conn:
        try:
            conn.deserialize(data)  # in-memory copy: the uploaded bytes are never written
            conn.execute("PRAGMA query_only = ON")
            conn.execute("PRAGMA trusted_schema = OFF")
            for name, without_rowid in _sqlite_tables(conn):
                if table_name is not None and name != table_name:
                    continue
                quoted = _quote(name)
                if without_rowid:  # no rowid: key and order rows by the declared primary key
                    key = [_quote(c) for c in _primary_key(conn, quoted)]
                    sql = f"SELECT {', '.join(key)}, * FROM {quoted} ORDER BY {', '.join(key)}"
                else:
                    key = ["rowid"]
                    sql = f"SELECT rowid, * FROM {quoted} ORDER BY rowid"
                cursor = conn.execute(sql)
                width = len(key)
                columns = _clean_headers([d[0] for d in cursor.description[width:]], name, 1)
                if len(columns) > limits.max_columns:
                    raise SourceLoadError(LoadErrorCode.TOO_MANY_COLUMNS, "too wide", table=name)
                rows = []
                for n, raw in enumerate(cursor, start=1):
                    if n > limits.max_rows:
                        raise SourceLoadError(LoadErrorCode.TOO_MANY_ROWS, "too long", table=name)
                    texts = [_cell_text(v, name, n) for v in raw[width:]]
                    pk = [_cell_text(v, name, n) for v in raw[:width]]
                    record_pk = pk[0] if width == 1 else json.dumps(pk, ensure_ascii=False)
                    rows.append(RawRow(n, dict(zip(columns, texts, strict=True)), record_pk))
                tables.append(LoadedTable(name, columns, tuple(rows)))
        except sqlite3.DatabaseError as exc:
            raise SourceLoadError(LoadErrorCode.MALFORMED, "unreadable sqlite database") from exc
    return tuple(tables)


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _sqlite_tables(conn: sqlite3.Connection) -> list[tuple[str, bool]]:
    """User tables in name order, flagged when declared WITHOUT ROWID."""
    listed = conn.execute("PRAGMA main.table_list").fetchall()
    return sorted(
        (name, bool(wr))
        for _schema, name, kind, _ncol, wr, _strict in listed
        if kind == "table" and not name.startswith("sqlite_")
    )


def _primary_key(conn: sqlite3.Connection, quoted: str) -> list[str]:
    info = conn.execute(f"PRAGMA table_info({quoted})").fetchall()
    return [row[1] for row in sorted((r for r in info if r[5]), key=lambda r: r[5])]


def _cell_text(value: Any, table: str | None, row: int) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        text = repr(value)
        # 1.234 is a fraction here; a fourth decimal keeps it from reading as 1.234 (= 1234) VND.
        return f"{text}0" if re.fullmatch(r"-?\d+\.\d{3}", text) else text
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        raise SourceLoadError(LoadErrorCode.UNSUPPORTED_CELL, "binary cell", table=table, row=row)
    return str(value)


def _clean_headers(cells: list[str], table: str | None, row: int) -> tuple[str, ...]:
    # NFC: the same Vietnamese header can be encoded two ways that look identical.
    headers = [unicodedata.normalize("NFC", cell).strip() for cell in cells]
    if not headers or not all(headers):
        raise SourceLoadError(
            LoadErrorCode.MISSING_HEADER, "blank column header", table=table, row=row
        )
    duplicates = sorted({h for h in headers if headers.count(h) > 1})
    if duplicates:
        raise SourceLoadError(
            LoadErrorCode.DUPLICATE_HEADER, f"duplicate headers {duplicates}", table=table, row=row
        )
    return tuple(headers)


def _build_table(
    name: str | None,
    grid: list[list[str]],
    header_row: int,
    limits: LoaderLimits,
    *,
    check_width: bool,
) -> LoadedTable:
    if len(grid) < header_row:
        raise SourceLoadError(
            LoadErrorCode.MISSING_HEADER, "no header row", table=name, row=header_row
        )
    body = grid[header_row - 1 :]
    width = len(body[0])
    if check_width:
        for offset, cells in enumerate(body[1:], start=header_row + 1):
            if cells and len(cells) != width:
                raise SourceLoadError(
                    LoadErrorCode.ROW_WIDTH_MISMATCH,
                    f"expected {width} cells, got {len(cells)}",
                    table=name,
                    row=offset,
                )
    # Drop columns that are empty in the header and every row (margins, trailing commas).
    used = [i for i in range(width) if any(i < len(r) and r[i].strip() for r in body)]
    if len(used) > limits.max_columns:
        raise SourceLoadError(LoadErrorCode.TOO_MANY_COLUMNS, f"limit is {limits.max_columns}")
    dropped = sum(1 for i in range(width) if i not in used)
    columns = _clean_headers([body[0][i] for i in used], name, header_row)
    rows, blanks = [], []
    for number, cells in enumerate(body[1:], start=header_row + 1):
        picked = [cells[i] if i < len(cells) else "" for i in used]
        if not any(c.strip() for c in picked):
            blanks.append(number)
            continue
        rows.append(RawRow(number, dict(zip(columns, picked, strict=True))))
    if len(rows) > limits.max_rows:
        raise SourceLoadError(LoadErrorCode.TOO_MANY_ROWS, f"limit is {limits.max_rows} rows")
    return LoadedTable(name, columns, tuple(rows), tuple(blanks), dropped, header_row)
