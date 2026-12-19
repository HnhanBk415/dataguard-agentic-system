"""Upload-time scope resolution, raw byte retention and scoped import reads for the API.

The branch scope of an upload is derived on the server from the file itself: the
selected table must have exactly one branch column whose every value is a known
tenant branch inside the uploader's scope. Anything else fails closed. Original
bytes are kept write-once under a content address so mapping confirmation can
materialize exactly what was uploaded.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import get_args

from dataguard.api.schemas import ColumnMappingProposal, ImportSchemaPreviewResponse
from dataguard.core.base import canonical_json
from dataguard.core.policy_model import Principal

from .loaders import LoadedSource, LoadedTable, load_source
from .mapping import (
    Entity,
    branch_columns,
    canonical_fields,
    propose_mapping,
    recognized_columns,
)
from .normalize import normalize_id
from .values import propose_values, total_rows

SAMPLE_ROWS = 5


class IntakeError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def raw_store_dir(db_path: Path) -> Path:
    return db_path.resolve().parent / "raw_sources"


def retain_raw(store: Path, sha256: str, data: bytes) -> None:
    """Write once; an existing blob must hold the same bytes."""
    if hashlib.sha256(data).hexdigest() != sha256:
        raise IntakeError("HASH_MISMATCH", "uploaded bytes do not match their digest")
    store.mkdir(parents=True, exist_ok=True)
    target = store / sha256
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() != sha256:
            raise IntakeError("RAW_STORE_CORRUPT", "stored source bytes changed")
        return
    partial = store / f".{sha256}.{os.getpid()}.part"
    partial.write_bytes(data)
    os.replace(partial, target)
    target.chmod(0o444)


def read_raw(store: Path, sha256: str) -> bytes | None:
    target = store / sha256
    if not target.exists():
        return None
    data = target.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise IntakeError("RAW_STORE_CORRUPT", "stored source bytes changed")
    return data


def select_table(source: LoadedSource, table_name: str | None) -> LoadedTable:
    if table_name is None and len(source.tables) == 1:
        return source.tables[0]
    for table in source.tables:
        if table.name == table_name:
            return table
    names = [t.name for t in source.tables]
    raise IntakeError("TABLE_REQUIRED", f"select one table with table_name from {names}")


def resolve_branches(
    conn: sqlite3.Connection, principal: Principal, table: LoadedTable
) -> frozenset[str]:
    """The verified branch set of a table, or an error. Never guesses a branch."""
    columns = branch_columns(table.columns)
    if not recognized_columns(table.columns):
        raise IntakeError(
            "NOT_RECONCILABLE", "source has no order, payment or settlement columns"
        )
    if len(columns) != 1:
        raise IntakeError("BRANCH_SCOPE_UNRESOLVED", "source needs exactly one branch column")
    found: set[str] = set()
    totals = total_rows(table)
    for row in table.rows:
        if row.row_number in totals:
            continue
        try:
            found.add(normalize_id(row.values[columns[0]]))
        except ValueError:
            raise IntakeError(
                "BRANCH_SCOPE_UNRESOLVED", f"row {row.row_number} has no valid branch"
            ) from None
    known = {
        r[0]
        for r in conn.execute(
            "SELECT branch_id FROM branches WHERE tenant_id = ?", (principal.tenant_id,)
        )
    }
    if not found or found - known:
        raise IntakeError("BRANCH_SCOPE_UNRESOLVED", "source names an unknown branch")
    if not found <= set(principal.branch_ids):
        raise PermissionError("source contains branches outside your scope")
    return frozenset(found)


_SCOPED_IMPORTS = """
    SELECT i.*, s.source_version, s.table_name, s.columns_json, s.header_row
    FROM imports i
    JOIN import_schemas s ON s.import_id = i.import_id AND s.file_sha256 = i.file_sha256
    WHERE i.tenant_id = :tenant
      AND s.source_version = (SELECT MAX(source_version) FROM import_schemas
                              WHERE import_id = i.import_id)
      AND json_array_length(s.branch_ids_json) > 0
      AND NOT EXISTS (SELECT 1 FROM json_each(s.branch_ids_json) b
                      WHERE b.value NOT IN (SELECT value FROM json_each(:branches)))
"""


def scoped_import(
    conn: sqlite3.Connection, principal: Principal, import_id: str
) -> sqlite3.Row | None:
    """Import with its current schema, only when the principal covers every branch in it."""
    return conn.execute(
        _SCOPED_IMPORTS + " AND i.import_id = :import_id",
        {
            "import_id": import_id,
            "tenant": principal.tenant_id,
            "branches": canonical_json(principal.branch_ids),
        },
    ).fetchone()


def list_scoped_imports(
    conn: sqlite3.Connection,
    principal: Principal,
    *,
    mapping_status: str | None,
    cursor: str | None,
    limit: int,
) -> list[sqlite3.Row]:
    return conn.execute(
        f"""WITH visible AS ({_SCOPED_IMPORTS}
               AND (:status IS NULL OR i.mapping_status = :status))
           SELECT import_id, filename, source_type, row_count, uploaded_by,
                  mapping_status, created_at
           FROM visible
           WHERE :cursor IS NULL OR (created_at, import_id) < (
               SELECT created_at, import_id FROM visible WHERE import_id = :cursor
           )
           ORDER BY created_at DESC, import_id DESC LIMIT :limit""",
        {
            "tenant": principal.tenant_id,
            "branches": canonical_json(principal.branch_ids),
            "status": mapping_status,
            "cursor": cursor,
            "limit": limit,
        },
    ).fetchall()


def infer_entity(columns: Sequence[str]) -> Entity:
    entities: tuple[Entity, ...] = get_args(Entity)
    return min(entities, key=lambda e: (len(propose_mapping(columns, e).missing_fields), e))


def best_table(source: LoadedSource) -> LoadedTable:
    """The sheet that looks most like reconciliation data; the first one when none stands out."""
    return max(source.tables, key=lambda t: recognized_columns(t.columns))


def schema_preview(
    row: sqlite3.Row, store: Path, entity: Entity | None
) -> ImportSchemaPreviewResponse:
    """Proposal is an untrusted suggestion; only PUT /mapping confirms anything."""
    columns = json.loads(row["columns_json"])
    warnings = []
    if entity is None:
        entity = infer_entity(columns)
        warnings.append(f"entity inferred as {entity}; pass ?entity= to choose")
    proposal = propose_mapping(columns, entity)
    if proposal.missing_fields:
        warnings.append(f"no column found for {list(proposal.missing_fields)}")
    if proposal.ambiguous_fields:
        warnings.append(f"confirm manually: {list(proposal.ambiguous_fields)} are ambiguous")
    samples: list[dict[str, object]] = []
    values = None
    data = read_raw(store, row["file_sha256"])
    if data is None:
        warnings.append("raw bytes were not retained for this import; no sample rows")
    else:
        table = load_source(
            data, row["source_type"], header_row=row["header_row"], table_name=row["table_name"]
        ).tables[0]
        samples = [dict(r.values) for r in table.rows[:SAMPLE_ROWS]]
        sure = {
            p.canonical_field: p.source_column
            for p in proposal.proposed_mapping
            if not p.ambiguous
        }
        values = propose_values(
            table, sure, has_currency_field="currency" in canonical_fields(entity)
        )
    return ImportSchemaPreviewResponse(
        import_id=row["import_id"],
        source_version=row["source_version"],
        detected_columns=columns,
        sample_rows=samples,
        proposed_mapping=[
            ColumnMappingProposal(
                canonical_field=p.canonical_field,
                source_column=p.source_column,
                confidence=p.confidence,
                ambiguous=p.ambiguous,
            )
            for p in proposal.proposed_mapping
        ],
        warnings=warnings,
        canonical_fields=list(canonical_fields(entity)),
        table_name=row["table_name"],
        header_row=row["header_row"],
        value_proposal=values,
    )
