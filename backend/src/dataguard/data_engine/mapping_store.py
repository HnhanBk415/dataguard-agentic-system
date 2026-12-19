"""SQLite storage for trusted import schemas and explicitly confirmed column mappings."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import uuid4

from dataguard.api.schemas import ConfirmMappingRequest
from dataguard.core.base import canonical_json, utc_now
from dataguard.core.policy_model import Principal, Role
from dataguard.data_engine.mapping import MappingError, validate_mapping


@dataclass(frozen=True)
class SavedMapping:
    import_id: str
    mapping_version: int
    mapping: ConfirmMappingRequest
    confirmed_by: str
    confirmed_at: str


def record_import_schema(
    conn: sqlite3.Connection,
    import_id: str,
    *,
    file_sha256: str,
    columns: Sequence[str],
    branch_ids: Sequence[str],
    table_name: str | None = None,
    header_row: int = 1,
) -> int:
    """Called inside the trusted intake transaction. Unresolved scope must be passed as []."""
    if not conn.in_transaction:
        raise RuntimeError("record_import_schema requires an intake transaction")
    if (
        isinstance(columns, str)
        or not columns
        or len(set(columns)) != len(columns)
        or any(not isinstance(c, str) or not c.strip() for c in columns)
    ):
        raise MappingError("invalid source columns")
    if isinstance(branch_ids, str) or any(
        not isinstance(b, str) or not b.strip() for b in branch_ids
    ):
        raise MappingError("invalid branch scope")
    latest = conn.execute(
        "SELECT * FROM import_schemas WHERE import_id=? ORDER BY source_version DESC LIMIT 1",
        (import_id,),
    ).fetchone()
    source = conn.execute(
        "SELECT tenant_id FROM imports WHERE import_id=? AND file_sha256=?",
        (import_id, file_sha256),
    ).fetchone()
    if source is None:
        raise MappingError("source identity mismatch")
    known = {r[0] for r in conn.execute("SELECT branch_id FROM branches WHERE tenant_id=?", source)}
    if set(branch_ids) - known:
        raise MappingError("unknown branch")
    metadata = (
        file_sha256,
        table_name,
        canonical_json(list(columns)),
        canonical_json(sorted(set(branch_ids))),
        header_row,
    )
    keys = ("file_sha256", "table_name", "columns_json", "branch_ids_json", "header_row")
    if latest and tuple(latest[k] for k in keys) == metadata:
        return latest["source_version"]
    version = latest["source_version"] + 1 if latest else 1
    conn.execute(
        "INSERT INTO import_schemas (import_id,source_version,file_sha256,table_name,columns_json,"
        "branch_ids_json,header_row) VALUES (?,?,?,?,?,?,?)",
        (import_id, version, *metadata),
    )
    if latest:
        conn.execute("UPDATE imports SET mapping_status='pending' WHERE import_id=?", (import_id,))
        conn.execute(
            "UPDATE mapping_versions SET status='superseded' WHERE import_id=? "
            "AND status IN ('confirmed','proposed')",
            (import_id,),
        )
        _advance_version(conn)
    return version


def _advance_version(conn: sqlite3.Connection) -> None:
    conn.execute(
        "UPDATE system_state SET data_version=data_version+1, updated_at=? WHERE id=1",
        (utc_now().isoformat(),),
    )


_SCOPED_SOURCE = """
    WITH accessible AS (SELECT s.*, i.mapping_version, i.mapping_status
    FROM imports i JOIN import_schemas s ON s.import_id=i.import_id
    WHERE i.import_id=? AND i.tenant_id=? AND i.file_sha256=s.file_sha256
      AND s.source_version=(
          SELECT MAX(source_version) FROM import_schemas WHERE import_id=i.import_id)
      AND json_array_length(s.branch_ids_json)>0
      AND NOT EXISTS (SELECT 1 FROM json_each(s.branch_ids_json) b
                      WHERE b.value NOT IN (SELECT value FROM json_each(?))))
"""


def _scope_args(import_id: str, principal: Principal) -> tuple[str, str, str]:
    return import_id, principal.tenant_id, canonical_json(principal.branch_ids)


def read_mapping(conn: sqlite3.Connection, import_id: str, principal: Principal) -> SavedMapping:
    """Read only the confirmed revision for the current source in the principal's scope."""
    row = conn.execute(
        _SCOPED_SOURCE + " SELECT m.* FROM accessible s JOIN mapping_versions m "
        "ON m.import_id=s.import_id AND m.version=s.mapping_version "
        "WHERE s.mapping_status='confirmed' AND m.status='confirmed' "
        "AND json_extract(m.mapping_json,'$.source_version')=s.source_version",
        _scope_args(import_id, principal),
    ).fetchone()
    if row is None:
        raise MappingError("confirmed mapping unavailable")
    return SavedMapping(
        import_id,
        row["version"],
        ConfirmMappingRequest.model_validate_json(row["mapping_json"]),
        row["confirmed_by"],
        row["confirmed_at"],
    )


def confirm_mapping(
    conn: sqlite3.Connection, import_id: str, principal: Principal, request: ConfirmMappingRequest
) -> SavedMapping:
    """Confirm on a dedicated connection. Serialize updates and preserve earlier revisions."""
    if Role.ADMIN not in principal.roles:
        raise PermissionError("admin role required")
    if conn.in_transaction:
        raise RuntimeError("confirmation requires a connection without an active transaction")
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        return confirm_in_transaction(conn, import_id, principal, request)


def confirm_in_transaction(
    conn: sqlite3.Connection, import_id: str, principal: Principal, request: ConfirmMappingRequest
) -> SavedMapping:
    if not conn.in_transaction or Role.ADMIN not in principal.roles:
        raise PermissionError("admin transaction required")
    source = conn.execute(
        _SCOPED_SOURCE + " SELECT columns_json,source_version FROM accessible",
        _scope_args(import_id, principal),
    ).fetchone()
    if source is None:
        raise PermissionError("import unavailable")
    if source["source_version"] != request.source_version:
        raise MappingError("stale source version")
    rules = request.value_rules
    validate_mapping(
        json.loads(source["columns_json"]),
        request.entity,
        request.column_mapping,
        default_currency=bool(rules and rules.default_currency),
    )
    # Left out when unused, so mappings confirmed before value rules existed stay identical.
    unused = {"value_rules"} if rules is None else set()
    payload = canonical_json(request.model_dump(mode="json", exclude=unused))
    latest = conn.execute(
        "SELECT * FROM mapping_versions WHERE import_id=? ORDER BY version DESC LIMIT 1",
        (import_id,),
    ).fetchone()
    if latest and latest["status"] == "confirmed" and latest["mapping_json"] == payload:
        return read_mapping(conn, import_id, principal)
    version = latest["version"] + 1 if latest else 1
    now = utc_now().isoformat()
    conn.execute(
        "UPDATE mapping_versions SET status='superseded' WHERE import_id=? "
        "AND status IN ('proposed','confirmed')",
        (import_id,),
    )
    conn.execute(
        "INSERT INTO mapping_versions "
        "(mapping_id,import_id,version,mapping_json,status,confirmed_by,confirmed_at) "
        "VALUES (?,?,?,?,'confirmed',?,?)",
        (uuid4().hex, import_id, version, payload, principal.user_id, now),
    )
    conn.execute(
        "UPDATE imports SET mapping_version=?, mapping_status='confirmed', "
        "schema_variant=? WHERE import_id=?",
        (version, request.schema_variant, import_id),
    )
    _advance_version(conn)
    return read_mapping(conn, import_id, principal)
