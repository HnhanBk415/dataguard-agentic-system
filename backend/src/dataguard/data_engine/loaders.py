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


@dataclass(frozen=True, slots=True)
class RawRow:
    row_number: int  # 1-based row in the sheet/file (header row included); ordinal for SQLite
    values: dict[str, str]
    record_pk: str | None = None  # SQLite rowid


@dataclass(frozen=True)
class LoadedTable:
    name: str | None  # sheet or table name; None for CSV
    columns: tuple[str, ...]
    rows: tuple[RawRow, ...]
    skipped_blank_rows: tuple[int, ...] = ()


@dataclass(frozen=True)
class LoadedSource:
    source_type: SourceType
    sha256: str
    size_bytes: int
    tables: tuple[LoadedTable, ...]
    encoding: str | None = None
    delimiter: str | None = None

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
    header_row: int = 1,
    delimiter: str | None = None,
    limits: LoaderLimits = LoaderLimits(),
) -> LoadedSource:
    """Load uploaded bytes. `header_row` skips title rows above the header (CSV/XLSX)."""
    if len(data) > limits.max_bytes:
        raise SourceLoadError(LoadErrorCode.FILE_TOO_LARGE, f"limit is {limits.max_bytes} bytes")
    if not data.strip():
        raise SourceLoadError(LoadErrorCode.EMPTY_SOURCE, "file is empty")
    _check_magic(data, source_type)
    digest = hashlib.sha256(data).hexdigest()
    if source_type == "csv":
        text, encoding = _decode(data)
        table, sep = _load_csv(text, header_row, delimiter, limits)
        return LoadedSource("csv", digest, len(data), (table,), encoding, sep)
    loader = _load_xlsx if source_type == "xlsx" else _load_sqlite
    tables = loader(data, header_row, limits)
    if not tables:
        raise SourceLoadError(LoadErrorCode.EMPTY_SOURCE, "no table with a header row")
    if sum(len(t.rows) for t in tables) > limits.max_rows:
        raise SourceLoadError(LoadErrorCode.TOO_MANY_ROWS, f"limit is {limits.max_rows} rows")
    return LoadedSource(source_type, digest, len(data), tables)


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
    text: str, header_row: int, delimiter: str | None, limits: LoaderLimits
) -> tuple[LoadedTable, str]:
    lines = text.splitlines()
    header_line = lines[header_row - 1] if len(lines) >= header_row else ""
    sep = delimiter or max(_DELIMITERS, key=lambda d: (header_line.count(d), d == ","))
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=sep, strict=True)
    grid: list[list[str]] = []
    try:
        for cells in reader:
            if len(grid) > limits.max_rows + header_row:
                raise SourceLoadError(LoadErrorCode.TOO_MANY_ROWS, f"limit is {limits.max_rows}")
            grid.append(cells)
    except csv.Error as exc:
        raise SourceLoadError(
            LoadErrorCode.MALFORMED, "invalid csv quoting", row=reader.line_num
        ) from exc
    return _build_table(None, grid, header_row, limits, check_width=True), sep


def _load_xlsx(data: bytes, header_row: int, limits: LoaderLimits) -> tuple[LoadedTable, ...]:
    from openpyxl import load_workbook  # heavy import, only when an xlsx arrives

    try:
        book = load_workbook(io.BytesIO(data), data_only=True)
    except (zipfile.BadZipFile, KeyError, OSError, ValueError) as exc:
        raise SourceLoadError(LoadErrorCode.MALFORMED, "unreadable xlsx workbook") from exc
    tables = []
    for sheet in book.worksheets:
        if sheet.max_column > limits.max_columns:
            raise SourceLoadError(LoadErrorCode.TOO_MANY_COLUMNS, "too wide", table=sheet.title)
        if sheet.max_row > limits.max_rows + header_row:
            raise SourceLoadError(LoadErrorCode.TOO_MANY_ROWS, "too long", table=sheet.title)
        grid = [
            [_cell_text(v, sheet.title, n) for v in values]
            for n, values in enumerate(sheet.iter_rows(values_only=True), start=1)
        ]
        if any(any(c.strip() for c in r) for r in grid):  # skip fully empty sheets
            tables.append(_build_table(sheet.title, grid, header_row, limits, check_width=False))
    return tuple(tables)


def _load_sqlite(data: bytes, _header_row: int, limits: LoaderLimits) -> tuple[LoadedTable, ...]:
    tables = []
    with closing(sqlite3.connect(":memory:")) as conn:
        try:
            conn.deserialize(data)  # in-memory copy: the uploaded bytes are never written
            conn.execute("PRAGMA query_only = ON")
            conn.execute("PRAGMA trusted_schema = OFF")
            names = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )]
            for name in names:
                quoted = '"' + name.replace('"', '""') + '"'
                cursor = conn.execute(f"SELECT rowid, * FROM {quoted} ORDER BY rowid")
                columns = _clean_headers([d[0] for d in cursor.description[1:]], name, 1)
                if len(columns) > limits.max_columns:
                    raise SourceLoadError(LoadErrorCode.TOO_MANY_COLUMNS, "too wide", table=name)
                rows = []
                for n, (rowid, *values) in enumerate(cursor, start=1):
                    if n > limits.max_rows:
                        raise SourceLoadError(LoadErrorCode.TOO_MANY_ROWS, "too long", table=name)
                    texts = [_cell_text(v, name, n) for v in values]
                    rows.append(RawRow(n, dict(zip(columns, texts, strict=True)), str(rowid)))
                tables.append(LoadedTable(name, columns, tuple(rows)))
        except sqlite3.DatabaseError as exc:
            raise SourceLoadError(LoadErrorCode.MALFORMED, "unreadable sqlite database") from exc
    return tuple(tables)


def _cell_text(value: Any, table: str | None, row: int) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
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
    return LoadedTable(name, columns, tuple(rows), tuple(blanks))
