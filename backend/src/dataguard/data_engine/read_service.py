"""Scoped, read-only SQLite adapter behind the MCP read gateway and the harness.

Implements `mcp.read_tools.ReadBackend` (8 reads) and `core.interfaces.DomainReadService`.
The tenant, branches and date window always come from the server-resolved TaskScope,
which must sit inside the authenticated principal. Every query filters on them before
rows leave SQLite, and nothing here writes. Raw notes are returned as untrusted data
for the gateway to sanitize; raw payloads, file hashes and other tenants never are.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import yaml

from dataguard.core.evidence import (
    EligibleLink,
    Evidence,
    EvidenceEligibility,
    SourceLocator,
)
from dataguard.core.policy_model import Capability, Principal, TaskScope
from dataguard.db.connection import get_connection

MAX_LIMIT = 100
_ALLOCATABLE = (
    EvidenceEligibility.VERIFIED_FOR_ALLOCATION.value,
    EvidenceEligibility.CONFIRMED_MANUAL.value,
)
_NOTE_KEYS = ("reference_note", "noi_dung", "memo")  # mapping aliases for the note column

# Rows inside tenant, branch set and [date_start, date_end_exclusive). julianday() folds
# the stored +07:00 offsets into one instant, so string comparison is never used.
_ORDERS = """SELECT * FROM orders WHERE tenant_id = :tenant
  AND branch_id IN (SELECT value FROM json_each(:branches))
  AND julianday(order_date) >= julianday(:start) AND julianday(order_date) < julianday(:end)
  AND (:orders IS NULL OR order_id IN (SELECT value FROM json_each(:orders)))"""
_PAYMENTS = """SELECT * FROM payments WHERE tenant_id = :tenant
  AND branch_scope IN (SELECT value FROM json_each(:branches))
  AND julianday(occurred_at) >= julianday(:start) AND julianday(occurred_at) < julianday(:end)
  AND (:payments IS NULL OR payment_id IN (SELECT value FROM json_each(:payments)))"""
_EVIDENCE = f"""SELECT e.* FROM evidence e WHERE e.tenant_id = :tenant
  AND (:evidence IS NULL OR e.evidence_id IN (SELECT value FROM json_each(:evidence)))
  AND NOT EXISTS (SELECT 1 FROM json_each(e.branch_scope_json) b
                  WHERE b.value NOT IN (SELECT value FROM json_each(:branches)))
  AND (e.order_id IS NULL OR e.order_id IN (SELECT order_id FROM ({_ORDERS})))
  AND (e.payment_id IS NULL OR e.payment_id IN (SELECT payment_id FROM ({_PAYMENTS})))"""


def _params(scope: TaskScope, selection: dict | None = None) -> dict:
    return {
        **{
            k: json.dumps(selection[k]) if selection else None
            for k in ("orders", "payments", "evidence", "records")
        },
        "tenant": scope.tenant_id,
        "branches": json.dumps(sorted(scope.branch_ids)),
        "start": scope.date_start.isoformat(),
        "end": scope.date_end_exclusive.isoformat(),
    }


def _page(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(int(limit), MAX_LIMIT)), max(0, int(offset))


class SqliteReadBackend:
    """One adapter for MCP reads and domain reads. Pass `conn` to reuse a snapshot."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        rules_path: Path | None = None,
        selection: dict | None = None,
    ):
        self.selection = selection
        self._db_path = Path(db_path) if db_path is not None else None
        self._rules_path = rules_path

    @contextmanager
    def _read(
        self, conn: sqlite3.Connection | None, principal: Principal, scope: TaskScope
    ) -> Iterator[sqlite3.Connection]:
        try:
            scope.validate_within_principal(principal)
        except ValueError as exc:
            raise PermissionError("task scope exceeds the authenticated principal") from exc
        if conn is not None:
            conn.row_factory = sqlite3.Row
            yield conn
            return
        if self._db_path is None:
            raise RuntimeError("no database connection or path configured")
        owned = get_connection(self._db_path, read_only=True)
        try:
            yield owned
        finally:
            owned.close()

    # -- MCP ReadBackend ---------------------------------------------------------------

    def inspect_schema(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
        *,
        import_id: str | None = None,
    ) -> dict[str, Any]:
        """Imports whose every source row lies in scope branches. No cell values."""
        with self._read(conn, principal, scope) as db:
            rows = db.execute(
                """SELECT i.import_id, i.source_type, i.filename, i.schema_variant,
                          i.mapping_version, i.mapping_status, i.row_count
                   FROM imports i WHERE i.tenant_id = :tenant
                     AND (:import_id IS NULL OR i.import_id = :import_id)
                     AND (:records IS NULL OR EXISTS (SELECT 1 FROM source_records x
                         WHERE x.import_id=i.import_id AND x.source_record_id IN
                         (SELECT value FROM json_each(:records))))
                     AND EXISTS (SELECT 1 FROM source_records s WHERE s.import_id = i.import_id)
                     AND NOT EXISTS (SELECT 1 FROM source_records s
                       WHERE s.import_id = i.import_id AND (s.branch_id IS NULL OR s.branch_id
                         NOT IN (SELECT value FROM json_each(:branches))))
                   ORDER BY i.import_id""",
                {**_params(scope, self.selection), "import_id": import_id},
            ).fetchall()
            imports = []
            for row in rows:
                sample = db.execute(
                    "SELECT raw_payload_json FROM source_records WHERE import_id = ? LIMIT 1",
                    (row["import_id"],),
                ).fetchone()
                columns = sorted(json.loads(sample[0])) if sample else []
                imports.append({**dict(row), "columns": columns})
        return {"imports": imports, "entities": ["orders", "payments", "settlement_records"]}

    def search_orders(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        size, skip = _page(limit, offset)
        with self._read(conn, principal, scope) as db:
            rows = db.execute(
                f"""SELECT order_id, tenant_id, branch_id, order_date, amount_vnd, currency,
                          payment_status, row_version FROM ({_ORDERS})
                    ORDER BY order_date, order_id LIMIT :size OFFSET :skip""",
                {**_params(scope, self.selection), "size": size, "skip": skip},
            ).fetchall()
        return [dict(r) for r in rows]

    def search_payments(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        size, skip = _page(limit, offset)
        with self._read(conn, principal, scope) as db:
            rows = db.execute(
                f"""SELECT p.payment_id, p.tenant_id, p.provider_id, p.provider_txn_id,
                          p.branch_scope, p.amount_vnd, p.currency, p.effective_status,
                          p.occurred_at, p.source_version,
                          (SELECT COUNT(*) FROM payment_source_links l
                           WHERE l.payment_id = p.payment_id
                    AND (:records IS NULL OR l.source_record_id IN
                        (SELECT value FROM json_each(:records)))) AS source_row_count,
                          (SELECT s.raw_payload_json FROM payment_source_links l
                           JOIN source_records s USING (source_record_id)
                           WHERE l.payment_id = p.payment_id
                    AND (:records IS NULL OR l.source_record_id IN
                        (SELECT value FROM json_each(:records)))
                           ORDER BY s.row_number LIMIT 1) AS raw
                   FROM ({_PAYMENTS}) p ORDER BY p.occurred_at, p.payment_id
                   LIMIT :size OFFSET :skip""",
                {**_params(scope, self.selection), "size": size, "skip": skip},
            ).fetchall()
        result = []
        for row in rows:
            item = {k: row[k] for k in row.keys() if k != "raw"}
            raw = json.loads(row["raw"]) if row["raw"] else {}
            item["reference_note"] = next((raw[k] for k in _NOTE_KEYS if k in raw), "")
            result.append(item)
        return result

    def reconcile_records(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
    ) -> dict[str, Any]:
        """Open discrepancies derived from stored evidence and allocations in scope."""
        with self._read(conn, principal, scope) as db:
            cases = _cases(db, scope, self.selection)
        counts = Counter(c["discrepancy_type"] for c in cases)
        return {"cases": cases, "summary": {"case_count": len(cases), "by_type": dict(counts)}}

    def get_record_evidence(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
        *,
        evidence_ids: list[str] | None = None,
    ) -> list[Evidence]:
        with self._read(conn, principal, scope) as db:
            rows = db.execute(
                f"""SELECT * FROM ({_EVIDENCE}) WHERE :ids IS NULL
                      OR evidence_id IN (SELECT value FROM json_each(:ids))
                    ORDER BY evidence_id LIMIT {MAX_LIMIT}""",
                {
                    **_params(scope, self.selection),
                    "ids": None if evidence_ids is None else json.dumps(evidence_ids),
                },
            ).fetchall()
        return [_evidence(row) for row in rows]

    def list_eligible_links(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
    ) -> list[EligibleLink]:
        """Per pair: bound = min(evidence bounds, payment, order); remaining = bound - active."""
        with self._read(conn, principal, scope) as db:
            rows = db.execute(
                f"""SELECT e.payment_id, e.order_id, o.branch_id,
                          json_group_array(e.evidence_id) AS evidence_ids,
                          MIN(SUM(e.amount_bound_vnd), p.amount_vnd, o.amount_vnd) AS max_amount,
                          MAX(e.evidence_version) AS version,
                          (SELECT COALESCE(SUM(a.amount_vnd), 0) FROM payment_allocations a
                           WHERE a.payment_id = e.payment_id AND a.order_id = e.order_id
                             AND a.status = 'Active') AS allocated
                   FROM ({_EVIDENCE}) e
                   JOIN payments p ON p.payment_id = e.payment_id
                   JOIN orders o ON o.order_id = e.order_id
                   WHERE e.revoked = 0 AND e.eligibility IN (SELECT value FROM json_each(:ok))
                     AND e.amount_bound_vnd IS NOT NULL AND p.effective_status = 'Confirmed'
                     AND p.branch_scope = o.branch_id AND p.currency = o.currency
                   GROUP BY e.payment_id, e.order_id ORDER BY e.payment_id, e.order_id""",
                {**_params(scope, self.selection), "ok": json.dumps(_ALLOCATABLE)},
            ).fetchall()
        return [
            EligibleLink(
                payment_id=r["payment_id"],
                order_id=r["order_id"],
                branch_id=r["branch_id"],
                evidence_ids=sorted(json.loads(r["evidence_ids"])),
                max_amount_vnd=r["max_amount"],
                existing_allocated_vnd=r["allocated"],
                remaining_bound_vnd=r["max_amount"] - r["allocated"],
                evidence_version=r["version"],
            )
            for r in rows
            if r["allocated"] <= r["max_amount"]  # over-allocated pairs surface as cases
        ]

    def get_business_rules(self, principal: Principal, scope: TaskScope) -> list[dict[str, Any]]:
        """Only the admin-approved registry; rulebook Markdown and notes are never rules."""
        scope.validate_within_principal(principal)
        if self._rules_path is None or not self._rules_path.exists():
            return []
        config = yaml.safe_load(self._rules_path.read_text(encoding="utf-8")) or {}
        if config.get("status") != "approved" or config.get("tenant_id") != scope.tenant_id:
            return []
        keys = ("rule_id", "timing", "severity", "description")
        return [
            {**{k: rule[k] for k in keys}, "version": config.get("version", 1)}
            for rule in config.get("rules", [])
        ]

    def generate_reconciliation_report(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
    ) -> dict[str, Any]:
        with self._read(conn, principal, scope) as db:
            params = _params(scope, self.selection)
            orders = db.execute(
                f"SELECT payment_status, COUNT(*), COALESCE(SUM(amount_vnd), 0) FROM ({_ORDERS}) "
                "GROUP BY payment_status",
                params,
            ).fetchall()
            payments = db.execute(
                f"SELECT effective_status, COUNT(*), COALESCE(SUM(amount_vnd), 0) "
                f"FROM ({_PAYMENTS}) GROUP BY effective_status",
                params,
            ).fetchall()
            allocated = db.execute(
                f"""SELECT COALESCE(SUM(a.amount_vnd), 0) FROM payment_allocations a
                    WHERE a.status = 'Active' AND a.tenant_id = :tenant
                      AND a.order_id IN (SELECT order_id FROM ({_ORDERS}))""",
                params,
            ).fetchone()[0]
            version = db.execute("SELECT data_version FROM system_state WHERE id = 1").fetchone()
            cases = _cases(db, scope, self.selection)
        return {
            "basis": "COMMITTED_STATE",
            "data_version": version[0] if version else 0,
            "branch_ids": sorted(scope.branch_ids),
            "orders_by_status": {r[0]: {"count": r[1], "amount_vnd": r[2]} for r in orders},
            "total_orders_vnd": sum(r[2] for r in orders),
            "payments_by_status": {r[0]: {"count": r[1], "amount_vnd": r[2]} for r in payments},
            "allocated_vnd": allocated,
            "open_cases": dict(Counter(c["discrepancy_type"] for c in cases)),
        }

    # -- DomainReadService -------------------------------------------------------------

    def get_evidence(
        self,
        conn: sqlite3.Connection,
        principal: Principal,
        scope: TaskScope,
        evidence_id: str,
    ) -> Evidence | None:
        found = self.get_record_evidence(conn, principal, scope, evidence_ids=[evidence_id])
        return found[0] if found else None


def _evidence(row: sqlite3.Row) -> Evidence:
    scope = json.loads(row["branch_scope_json"])
    locator = json.loads(row["locator_json"])
    revoked = bool(row["revoked"])
    return Evidence(
        evidence_id=row["evidence_id"],
        tenant_id=row["tenant_id"],
        branch_scope=scope,
        relation=row["relation"],
        claim=row["claim"],
        source_locator=SourceLocator(
            source_id=locator.get("source_id", row["source_id"]),
            source_type=locator.get("source_type", "csv"),
            source_hash=row["source_hash"],
            sheet=locator.get("sheet"),
            row=locator.get("row"),
            record_pk=locator.get("record_pk"),
        ),
        source_record_id=row["source_record_id"],
        canonical_entity_ids=[x for x in (row["payment_id"], row["order_id"]) if x],
        payment_id=row["payment_id"],
        order_id=row["order_id"],
        amount_bound_vnd=row["amount_bound_vnd"],
        eligibility=row["eligibility"],
        capability=Capability(
            tenant_id=row["tenant_id"],
            branch_scope=scope,
            classification=row["classification"],
            allowed_uses=json.loads(row["allowed_uses_json"]),
            amount_bound_vnd=row["amount_bound_vnd"],
            trusted=row["eligibility"] in _ALLOCATABLE and not revoked,
            revoked=revoked,
        ),
        evidence_version=row["evidence_version"],
    )


def _case(kind: str, branch: str, amount: int, evidence: list[str], **ids: str | None) -> dict:
    key = ids.get("order_id") or ids.get("payment_id")
    return {
        "case_id": f"CASE-{kind}-{key}",
        "branch_id": branch,
        "discrepancy_type": kind,
        "order_id": ids.get("order_id"),
        "payment_id": ids.get("payment_id"),
        "amount_vnd": amount,
        "evidence_ids": sorted(evidence),
        "status": "Open",
    }


def _cases(
    db: sqlite3.Connection, scope: TaskScope, selection: dict | None = None
) -> list[dict[str, Any]]:
    """Detection only: these are not review_cases rows and nothing is written.

    Replaced by the reconciliation engine (BE-01B branches 6-9) once it lands.
    """
    params = {**_params(scope, selection), "ok": json.dumps(_ALLOCATABLE)}
    cases = []
    for o in db.execute(
        f"""SELECT o.order_id, o.branch_id, o.amount_vnd, o.payment_status,
                   COALESCE(SUM(e.amount_bound_vnd), 0) AS covered,
                   json_group_array(e.evidence_id) AS ids
            FROM ({_ORDERS}) o LEFT JOIN ({_EVIDENCE}) e ON e.order_id = o.order_id
              AND e.revoked = 0 AND e.eligibility IN (SELECT value FROM json_each(:ok))
            GROUP BY o.order_id ORDER BY o.order_id""",
        params,
    ):
        ids = [x for x in json.loads(o["ids"]) if x]
        if o["payment_status"] == "Paid" or not ids:
            continue
        kind = "STATUS_MISMATCH" if o["covered"] >= o["amount_vnd"] else "PARTIAL_PAYMENT"
        cases.append(_case(kind, o["branch_id"], o["amount_vnd"], ids, order_id=o["order_id"]))
    for p in db.execute(
        f"""SELECT p.payment_id, p.branch_scope, p.amount_vnd, p.effective_status,
                   (SELECT COUNT(*) FROM payment_source_links l
                    WHERE l.payment_id = p.payment_id
                    AND (:records IS NULL OR l.source_record_id IN
                        (SELECT value FROM json_each(:records)))) AS n_rows,
                   (SELECT json_group_array(e.evidence_id) FROM ({_EVIDENCE}) e
                    WHERE e.payment_id = p.payment_id) AS ids,
                   (SELECT COUNT(*) FROM ({_EVIDENCE}) e WHERE e.payment_id = p.payment_id
                    AND e.revoked = 0 AND e.eligibility IN (SELECT value FROM json_each(:ok)))
                    AS usable
            FROM ({_PAYMENTS}) p ORDER BY p.payment_id""",
        params,
    ):
        ids = [x for x in json.loads(p["ids"]) if x]
        found = {"payment_id": p["payment_id"]}
        if p["effective_status"] == "Reversed":
            cases.append(
                _case("REVERSED_PAYMENT", p["branch_scope"], p["amount_vnd"], ids, **found)
            )
        elif not p["usable"]:
            kind = "AMBIGUOUS_MATCH" if ids else "UNMATCHED_PAYMENT"
            cases.append(_case(kind, p["branch_scope"], p["amount_vnd"], ids, **found))
        if p["n_rows"] > 1:
            kind = "CONFIRMED_SOURCE_DUPLICATE"
            cases.append(_case(kind, p["branch_scope"], p["amount_vnd"], ids, **found))
    return cases
