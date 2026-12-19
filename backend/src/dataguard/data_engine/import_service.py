"""Register an immutable source, then materialize its admin-confirmed mapping."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from uuid import uuid4

from dataguard.api.schemas import ConfirmMappingRequest
from dataguard.core.base import canonical_json, utc_now
from dataguard.core.evidence import SourceLocator
from dataguard.core.policy_model import Principal, Role
from dataguard.evidence.graph import RecordNode, provenance_edges, record_edges

from .fingerprint import import_fingerprint
from .loaders import LoadedSource, LoadedTable, SourceType, load_source
from .mapping import MappingError
from .mapping_store import confirm_in_transaction, read_mapping, record_import_schema
from .normalize import (
    NormalizationError,
    PaymentCandidate,
    deduplicate_payments,
    normalize_row,
    normalize_timestamp,
)
from .values import total_rows


class ImportConflict(ValueError):
    """A source cannot be materialized without altering previously recorded facts."""


@dataclass(frozen=True)
class Registration:
    import_id: str
    fingerprint: str
    created: bool


@dataclass(frozen=True)
class ImportResult:
    import_id: str
    source_records: int
    payment_links: int
    replayed: bool


def _table(source: LoadedSource, name: str | None) -> LoadedTable:
    if name is None and len(source.tables) == 1:
        return source.tables[0]
    for table in source.tables:
        if table.name == name:
            return table
    raise ImportConflict("select one available source table")


def _writer(conn: sqlite3.Connection, principal: Principal) -> None:
    if not {Role.ADMIN, Role.REQUESTER}.intersection(principal.roles):
        raise PermissionError("import write access required")
    if conn.in_transaction:
        raise RuntimeError("import requires a connection without an active transaction")


def _advance_version(conn: sqlite3.Connection, now: str) -> None:
    conn.execute(
        "UPDATE system_state SET data_version=data_version+1, updated_at=? WHERE id=1", (now,)
    )


def register_import(
    conn: sqlite3.Connection,
    principal: Principal,
    filename: str,
    data: bytes,
    source_type: SourceType,
    *,
    verified_branches: frozenset[str],
    table_name: str | None = None,
    header_row: int | None = None,
) -> Registration:
    """Intake supplies the selected table's verified scope; this is not an HTTP input."""
    _writer(conn, principal)
    if not verified_branches or not verified_branches.issubset(principal.branch_ids):
        raise PermissionError("import scope unavailable")
    source = load_source(data, source_type, header_row=header_row, table_name=table_name)
    table = _table(source, table_name)
    row_count = len(table.rows) - len(total_rows(table))
    schema = dict(
        file_sha256=source.sha256,
        columns=table.columns,
        branch_ids=sorted(verified_branches),
        table_name=table.name,
        header_row=table.header_row,
    )
    key = import_fingerprint(principal.tenant_id, source.sha256, filename)
    now = utc_now().isoformat()
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        import_id = uuid4().hex
        inserted = conn.execute(
            """INSERT INTO imports (import_id,tenant_id,source_type,filename,file_sha256,
               schema_variant,row_count,uploaded_by,created_at) VALUES (?,?,?,?,?,'unmapped',?,?,?)
               ON CONFLICT (tenant_id,file_sha256,filename) DO NOTHING""",
            (
                import_id,
                principal.tenant_id,
                source_type,
                filename,
                source.sha256,
                row_count,
                principal.user_id,
                now,
            ),
        )
        if not inserted.rowcount:
            existing = conn.execute(
                """SELECT i.import_id FROM imports i JOIN import_schemas s USING(import_id)
                   WHERE i.tenant_id=? AND i.file_sha256=? AND i.filename=? AND i.source_type=?
                     AND s.source_version=(SELECT MAX(source_version) FROM import_schemas
                                           WHERE import_id=i.import_id)
                     AND s.file_sha256=i.file_sha256 AND s.table_name IS ?
                     AND s.branch_ids_json=? AND s.columns_json=?
                     AND s.header_row=?""",
                (
                    principal.tenant_id,
                    source.sha256,
                    filename,
                    source_type,
                    table.name,
                    canonical_json(sorted(verified_branches)),
                    canonical_json(table.columns),
                    table.header_row,
                ),
            ).fetchone()
            if existing is None:
                # The uploader may still correct the sheet or header row until it is confirmed.
                existing = conn.execute(
                    """SELECT import_id FROM imports i
                       WHERE tenant_id=? AND file_sha256=? AND filename=? AND source_type=?
                         AND uploaded_by=? AND mapping_status IN ('pending','rejected')
                         AND NOT EXISTS (SELECT 1 FROM source_records r
                                         WHERE r.import_id=i.import_id)""",
                    (
                        principal.tenant_id,
                        source.sha256,
                        filename,
                        source_type,
                        principal.user_id,
                    ),
                ).fetchone()
                if existing is not None:
                    record_import_schema(conn, existing[0], **schema)
                    conn.execute(
                        "UPDATE imports SET row_count=? WHERE import_id=?", (row_count, existing[0])
                    )
            if existing is None:
                raise ImportConflict("registered source unavailable for this scope or table")
            return Registration(existing[0], key, False)
        record_import_schema(conn, import_id, **schema)
        _advance_version(conn, now)
        return Registration(import_id, key, True)


def _link_order(
    conn: sqlite3.Connection, tenant: str, values: dict[str, str | int], now: str
) -> None:
    args = {**values, "tenant": tenant, "now": now}
    conn.execute(
        """INSERT INTO orders (
               order_id, tenant_id, branch_id, order_date, amount_vnd,
               currency, payment_status, updated_at
           ) VALUES (
               :order_id, :tenant, :branch_id, :order_date, :amount_vnd,
               :currency, :payment_status, :now
           ) ON CONFLICT (order_id) DO NOTHING""",
        args,
    )
    stored = conn.execute(
        """SELECT order_date, amount_vnd, currency FROM orders
           WHERE order_id = :order_id AND tenant_id = :tenant AND branch_id = :branch_id""",
        args,
    ).fetchone()
    if (
        stored is None
        or normalize_timestamp(stored["order_date"]) != values["order_date"]
        or stored["amount_vnd"] != values["amount_vnd"]
        or stored["currency"] != values["currency"]
    ):
        raise ImportConflict("conflicting order in the canonical ledger")


def _link_payment(
    conn: sqlite3.Connection, tenant: str, candidate: PaymentCandidate, now: str
) -> str:
    values = dict(candidate.values)
    args = {**values, "payment_id": uuid4().hex, "tenant": tenant}
    conn.execute(
        """INSERT INTO payments (payment_id,tenant_id,provider_id,provider_txn_id,branch_scope,
           amount_vnd,currency,effective_status,occurred_at)
           VALUES (:payment_id,:tenant,:provider_id,:provider_txn_id,:branch_scope,
                   :amount_vnd,:currency,:effective_status,:occurred_at)
           ON CONFLICT (tenant_id,provider_id,provider_txn_id) DO NOTHING""",
        args,
    )
    existing = conn.execute(
        """SELECT payment_id,amount_vnd,currency,effective_status,occurred_at FROM payments
           WHERE tenant_id=:tenant AND provider_id=:provider_id AND provider_txn_id=:provider_txn_id
             AND branch_scope=:branch_scope""",
        args,
    ).fetchone()
    if (
        existing is None
        or any(existing[k] != values[k] for k in ("amount_vnd", "currency", "effective_status"))
        or normalize_timestamp(existing["occurred_at"]) != values["occurred_at"]
    ):
        raise ImportConflict("conflicting provider transaction")
    conn.executemany(
        """INSERT INTO payment_source_links
           (link_id,tenant_id,payment_id,source_record_id,verified_by_rule,created_at)
           VALUES (?,?,?,?,'R08_PROVIDER_TXN_IDENTITY',?)""",
        ((uuid4().hex, tenant, existing["payment_id"], ref, now) for ref in candidate.row_refs),
    )
    return str(existing["payment_id"])


def _restore_import_provenance(
    conn: sqlite3.Connection, tenant_id: str, import_id: str, entity: str, now: str
) -> None:
    """Complete the canonical links for imports processed before provenance was recorded."""
    rows = conn.execute(
        """SELECT s.source_record_id, s.normalized_json, l.payment_id
           FROM source_records s
           LEFT JOIN payment_source_links l
             ON l.source_record_id = s.source_record_id AND l.tenant_id = s.tenant_id
           WHERE s.tenant_id = ? AND s.import_id = ?
             AND NOT EXISTS (
                 SELECT 1 FROM evidence_edges e
                 WHERE e.tenant_id = s.tenant_id AND e.edge_type = 'EXTRACTED_FROM'
                   AND e.from_node_type = 'SourceRecord' AND e.to_node_type = 'Source'
                   AND e.from_node_id = s.source_record_id AND e.to_node_id = s.import_id
             )""",
        (tenant_id, import_id),
    ).fetchall()
    provenance: list[RecordNode] = []
    for row in rows:
        entity_id = row["payment_id"]
        if entity == "orders":
            values = json.loads(row["normalized_json"])
            _link_order(conn, tenant_id, values, now)
            entity_id = str(values["order_id"])
        if entity == "payments" and entity_id is None:
            raise ImportConflict("processed payment has no canonical source link")
        provenance.append(RecordNode(row["source_record_id"], import_id, entity_id))
    if record_edges(conn, tenant_id, provenance_edges(provenance, ()), now):
        _advance_version(conn, now)


def materialize_import(
    conn: sqlite3.Connection,
    principal: Principal,
    import_id: str,
    data: bytes,
    source_type: SourceType,
    *,
    confirmation: ConfirmMappingRequest | None = None,
) -> ImportResult:
    """Use the original bytes from intake. All records, links and the receipt commit together."""
    _writer(conn, principal)
    digest = hashlib.sha256(data).hexdigest()
    # Schema rows are append-only, so the file can be parsed before taking the write lock.
    layout = conn.execute(
        "SELECT header_row, table_name FROM import_schemas WHERE import_id=? AND file_sha256=? "
        "ORDER BY source_version DESC LIMIT 1",
        (import_id, digest),
    ).fetchone()
    header_row, table_name = layout or (None, None)
    source = load_source(data, source_type, header_row=header_row, table_name=table_name)
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        if confirmation is not None:
            confirm_in_transaction(conn, import_id, principal, confirmation)
        saved = read_mapping(conn, import_id, principal)
        mapping = saved.mapping
        schema = conn.execute(
            """SELECT s.* FROM import_schemas s JOIN imports i USING(import_id)
               WHERE s.import_id=? AND i.tenant_id=? AND i.source_type=? AND s.source_version=?
                 AND s.file_sha256=?""",
            (import_id, principal.tenant_id, source_type, mapping.source_version, source.sha256),
        ).fetchone()
        if schema is None or (schema["header_row"], schema["table_name"]) != (
            header_row,
            table_name,
        ):
            raise ImportConflict("source differs from the confirmed schema")
        table = _table(source, schema["table_name"])
        if table.name != schema["table_name"] or list(table.columns) != json.loads(
            schema["columns_json"]
        ):
            raise ImportConflict("table differs from the confirmed schema")
        receipt = conn.execute(
            "SELECT * FROM import_receipts WHERE import_id=?", (import_id,)
        ).fetchone()
        if receipt:
            if (receipt["mapping_version"], receipt["source_version"]) != (
                saved.mapping_version,
                mapping.source_version,
            ):
                raise ImportConflict("source was already processed under another revision")
            _restore_import_provenance(
                conn, principal.tenant_id, import_id, mapping.entity, utc_now().isoformat()
            )
            return ImportResult(
                import_id, receipt["source_records"], receipt["payment_links"], True
            )
        if conn.execute(
            "SELECT 1 FROM source_records WHERE import_id=? LIMIT 1", (import_id,)
        ).fetchone():
            raise ImportConflict("existing source records have no import receipt")

        branches = frozenset(json.loads(schema["branch_ids_json"]))
        now = utc_now().isoformat()
        payments = []
        provenance: list[RecordNode] = []
        skipped = set(mapping.value_rules.skipped_rows) if mapping.value_rules else set()
        if not skipped <= set(total_rows(table)):
            raise MappingError("only recognized total rows can be skipped")
        kept = [row for row in table.rows if row.row_number not in skipped]
        for row in kept:
            try:
                normalized = normalize_row(
                    row.values,
                    mapping.entity,
                    mapping.column_mapping,
                    known_branches=branches,
                    rules=mapping.value_rules,
                )
            except NormalizationError as exc:
                raise NormalizationError(exc.field, exc.code, row.row_number) from exc
            locator = SourceLocator(
                source_id=import_id,
                source_type=source_type,
                source_hash=source.sha256,
                sheet=table.name,
                row=row.row_number,
                record_pk=row.record_pk,
            )
            record_id = uuid4().hex
            conn.execute(
                """INSERT INTO source_records (source_record_id,import_id,tenant_id,branch_id,
                   source_hash,sheet_name,row_number,record_pk,raw_payload_json,normalized_json,
                   created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record_id,
                    locator.source_id,
                    principal.tenant_id,
                    normalized.get("branch_id", normalized.get("branch_scope")),
                    locator.source_hash,
                    locator.sheet,
                    locator.row,
                    locator.record_pk,
                    canonical_json(row.values),
                    canonical_json(normalized),
                    now,
                ),
            )
            if mapping.entity == "orders":
                _link_order(conn, principal.tenant_id, normalized, now)
                provenance.append(RecordNode(record_id, import_id, str(normalized["order_id"])))
            elif mapping.entity == "payments":
                payments.append((record_id, normalized))
            else:
                provenance.append(RecordNode(record_id, import_id))
        candidates, conflicts = deduplicate_payments(principal.tenant_id, payments)
        if conflicts:
            raise ImportConflict("conflicting provider transaction")
        for candidate in candidates:
            payment_id = _link_payment(conn, principal.tenant_id, candidate, now)
            provenance.extend(
                RecordNode(str(row_ref), import_id, payment_id) for row_ref in candidate.row_refs
            )
        record_edges(conn, principal.tenant_id, provenance_edges(provenance, ()), now)
        conn.execute(
            "INSERT INTO import_receipts VALUES (?,?,?,?,?)",
            (
                import_id,
                saved.mapping_version,
                mapping.source_version,
                len(kept),
                len(payments),
            ),
        )
        _advance_version(conn, now)
        return ImportResult(import_id, len(kept), len(payments), False)
