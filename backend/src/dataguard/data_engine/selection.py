"""Resolve confirmed source versions before the planner reads any records."""

import json
import sqlite3
from collections import defaultdict
from datetime import datetime

from dataguard.core.base import utc_now
from dataguard.core.evidence import SourceLocator
from dataguard.core.policy_model import Principal
from dataguard.data_engine.intake import scoped_import
from dataguard.data_engine.mapping_store import read_mapping
from dataguard.evidence.graph import provenance_edges, record_edges
from dataguard.evidence.registry import build_evidence, record_evidence
from dataguard.reconciliation.matcher import (
    match_records,
    order_fact,
    payment_fact,
    settlement_fact,
)


def resolve_selection(
    db: sqlite3.Connection,
    principal: Principal,
    ids: list[str],
    branches: list[str],
    start: datetime,
    end: datetime,
) -> dict:
    """Only trusted metadata and evidence are written. No external calls in this transaction."""
    if len(ids) != len(set(ids)) or len(ids) > 32 or not set(branches) <= set(principal.branch_ids):
        raise ValueError("Invalid selection")
    sources, locators, orders, payments, settlements = [], {}, {}, {}, []
    refs = defaultdict(list)
    params = dict(
        tenant=principal.tenant_id,
        branches=json.dumps(branches),
        start=start.isoformat(),
        end=end.isoformat(),
    )
    db.execute("BEGIN IMMEDIATE")
    with db:
        for iid in sorted(ids):
            # The caller must cover every branch in the file; the row query below then keeps
            # only the branches this run asked for.
            source = scoped_import(db, principal, iid)
            if not source or source["mapping_status"] != "confirmed":
                raise ValueError("Unavailable import")
            mapping = read_mapping(db, iid, principal).mapping
            receipt = db.execute(
                "SELECT * FROM import_receipts WHERE import_id=?", (iid,)
            ).fetchone()
            if receipt and (
                receipt["mapping_version"] != source["mapping_version"]
                or receipt["source_version"] != source["source_version"]
            ):
                raise ValueError("Mapping has changed")
            entity = mapping.entity
            rows = db.execute(
                """
                SELECT s.*, l.payment_id, p.effective_status AS live_status
                FROM source_records s
                LEFT JOIN payment_source_links l ON l.source_record_id=s.source_record_id
                  AND l.tenant_id=s.tenant_id
                LEFT JOIN payments p ON p.payment_id=l.payment_id AND p.tenant_id=s.tenant_id
                WHERE s.import_id=:id AND s.tenant_id=:tenant AND s.source_hash=:digest
                  AND s.branch_id IN (SELECT value FROM json_each(:branches))
                  AND (:entity='settlement_records' OR (
                    julianday(coalesce(json_extract(s.normalized_json,'$.order_date'),p.occurred_at))
                      >= julianday(:start) AND
                    julianday(coalesce(json_extract(s.normalized_json,'$.order_date'),p.occurred_at))
                      < julianday(:end)))
                ORDER BY s.row_number, s.source_record_id""",
                dict(params, id=iid, digest=source["file_sha256"], entity=entity),
            ).fetchall()
            if not rows:
                raise ValueError("No records in selected period")
            sources.append(
                dict(
                    import_id=iid,
                    filename=source["filename"],
                    entity=entity,
                    row_count=len(rows),
                    ready=True,
                    digest=source["file_sha256"],
                    version=source["mapping_version"],
                )
            )
            for r in rows:
                rid = r["source_record_id"]
                v = json.loads(r["normalized_json"])
                locators[rid] = SourceLocator(
                    source_id=iid,
                    source_type=source["source_type"],
                    source_hash=r["source_hash"],
                    sheet=r["sheet_name"],
                    row=r["row_number"],
                    record_pk=r["record_pk"],
                )
                if entity == "orders":
                    if v["order_id"] in orders:
                        raise ValueError("Overlapping order sources")
                    orders[v["order_id"]] = order_fact(v, (rid,))
                elif entity == "payments":
                    pid = r["payment_id"]
                    if not pid or not r["live_status"]:
                        raise ValueError("Missing payment")
                    v["effective_status"] = r["live_status"]
                    note = json.loads(r["raw_payload_json"]).get(
                        mapping.column_mapping.get("reference_note", ""), ""
                    )
                    refs[pid].append(rid)
                    payments[pid] = payment_fact(
                        pid, v, tuple(refs[pid]), reference_note=note or ""
                    )
                else:
                    settlements.append(settlement_fact(v, rid))
        if not orders or not payments:
            raise ValueError("Select orders and payments")
        result = match_records(list(orders.values()), list(payments.values()), settlements)
        records = build_evidence(principal.tenant_id, result, payments.values(), locators)
        now = utc_now().isoformat()
        added = record_evidence(db, records)
        edges = record_edges(db, principal.tenant_id, provenance_edges((), records), now)
        if added or edges:
            db.execute(
                "UPDATE system_state SET data_version=data_version+1,updated_at=? WHERE id=1",
                (now,),
            )
        return dict(
            sources=sources,
            orders=sorted(orders),
            payments=sorted(payments),
            evidence=sorted(e.evidence_id for e in records),
            records=sorted(locators),
        )
