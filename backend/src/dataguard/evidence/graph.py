"""Provenance graph adjacency tables and traversal.

Edges use the frozen vocabulary and direction that BE2's capability check reads:
SourceRecord -EXTRACTED_FROM-> Source, SourceRecord -REPRESENTS-> CanonicalEntity,
CanonicalEntity -MATCHED_BY-> Evidence. `trace_evidence` walks them back from an
evidence handle to the raw rows and file hashes, and reports any break.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field

from dataguard.core.evidence import Evidence, ProvenanceEdge
from dataguard.core.evidence import ProvenanceEdgeType as E
from dataguard.core.evidence import ProvenanceNodeType as N

_ABBR = {E.EXTRACTED_FROM: "EXT", E.REPRESENTS: "REP", E.MATCHED_BY: "MAT"}


class EdgeConflict(ValueError):
    """An edge ID is already stored with different endpoints."""


@dataclass(frozen=True, slots=True)
class RecordNode:
    source_record_id: str
    source_id: str  # import_id
    entity_id: str | None = None  # canonical order/payment this row represents


def _edge(kind: E, from_type: N, from_id: str, to_type: N, to_id: str) -> ProvenanceEdge:
    return ProvenanceEdge(
        edge_id=f"ED-{_ABBR[kind]}-{from_id}-{to_id}",
        edge_type=kind,
        from_node_type=from_type,
        from_node_id=from_id,
        to_node_type=to_type,
        to_node_id=to_id,
    )


def provenance_edges(
    records: Iterable[RecordNode], evidence: Iterable[Evidence]
) -> tuple[ProvenanceEdge, ...]:
    edges: dict[str, ProvenanceEdge] = {}
    for r in records:
        for e in (
            _edge(E.EXTRACTED_FROM, N.SOURCE_RECORD, r.source_record_id, N.SOURCE, r.source_id),
            *(
                [
                    _edge(
                        E.REPRESENTS,
                        N.SOURCE_RECORD,
                        r.source_record_id,
                        N.CANONICAL_ENTITY,
                        r.entity_id,
                    )
                ]
                if r.entity_id
                else []
            ),
        ):
            edges[e.edge_id] = e
    for ev in evidence:
        for entity in dict.fromkeys(x for x in (ev.order_id, ev.payment_id) if x):
            e = _edge(E.MATCHED_BY, N.CANONICAL_ENTITY, entity, N.EVIDENCE, ev.evidence_id)
            edges[e.edge_id] = e
    return tuple(sorted(edges.values(), key=lambda e: e.edge_id))


def record_edges(
    conn: sqlite3.Connection, tenant_id: str, edges: Iterable[ProvenanceEdge], created_at: str
) -> int:
    """Append inside the caller's transaction; stored edges are never rewritten."""
    if not conn.in_transaction:
        raise RuntimeError("record_edges requires the caller's write transaction")
    inserted = 0
    for e in edges:
        values = (
            tenant_id,
            e.edge_type.value,
            e.from_node_type.value,
            e.from_node_id,
            e.to_node_type.value,
            e.to_node_id,
            e.version,
        )
        stored = conn.execute(
            "SELECT tenant_id, edge_type, from_node_type, from_node_id, to_node_type, "
            "to_node_id, version FROM evidence_edges WHERE edge_id = ?",
            (e.edge_id,),
        ).fetchone()
        if stored is not None:
            if tuple(stored) != values:
                raise EdgeConflict(f"edge {e.edge_id} differs from the stored edge")
            continue
        conn.execute(
            "INSERT INTO evidence_edges VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (e.edge_id, *values, created_at),
        )
        inserted += 1
    return inserted


@dataclass(frozen=True)
class SourceRow:
    source_record_id: str
    source_id: str
    filename: str
    file_sha256: str
    sheet: str | None
    row_number: int | None
    record_pk: str | None


@dataclass(frozen=True)
class ProvenanceTrace:
    evidence_id: str
    entities: tuple[str, ...]
    evidence_row: SourceRow | None  # the row the evidence cites
    entity_rows: dict[str, tuple[SourceRow, ...]] = field(default_factory=dict)
    problems: tuple[str, ...] = ()

    @property
    def verified(self) -> bool:
        return not self.problems and self.evidence_row is not None


def _source_row(conn: sqlite3.Connection, tenant_id: str, record_id: str) -> SourceRow | None:
    row = conn.execute(
        """SELECT s.source_record_id, s.import_id, i.filename, i.file_sha256, s.source_hash,
                  s.sheet_name, s.row_number, s.record_pk,
                  (SELECT to_node_id FROM evidence_edges WHERE tenant_id = s.tenant_id
                     AND edge_type = 'EXTRACTED_FROM' AND from_node_type = 'SourceRecord'
                     AND from_node_id = s.source_record_id) AS extracted_from
           FROM source_records s JOIN imports i USING (import_id)
           WHERE s.source_record_id = ? AND s.tenant_id = ?""",
        (record_id, tenant_id),
    ).fetchone()
    if row is None or row["source_hash"] != row["file_sha256"]:
        return None
    if row["extracted_from"] != row["import_id"]:
        return None
    return SourceRow(
        row["source_record_id"],
        row["import_id"],
        row["filename"],
        row["file_sha256"],
        row["sheet_name"],
        row["row_number"],
        row["record_pk"],
    )


def trace_evidence(conn: sqlite3.Connection, tenant_id: str, evidence_id: str) -> ProvenanceTrace:
    """Evidence -> matched entities -> representing rows -> source files, with checks."""
    ev = conn.execute(
        "SELECT * FROM evidence WHERE evidence_id = ? AND tenant_id = ?", (evidence_id, tenant_id)
    ).fetchone()
    if ev is None:
        return ProvenanceTrace(evidence_id, (), None, problems=("evidence not found",))
    problems = []
    cited = _source_row(conn, tenant_id, ev["source_record_id"])
    if cited is None:
        problems.append("cited source row is missing, unanchored or its hash differs")
    elif (cited.source_id, cited.file_sha256) != (ev["source_id"], ev["source_hash"]):
        problems.append("evidence source does not match its cited row")
    entities = tuple(
        r[0]
        for r in conn.execute(
            "SELECT from_node_id FROM evidence_edges WHERE tenant_id = ? AND edge_type = "
            "'MATCHED_BY' AND to_node_type = 'Evidence' AND to_node_id = ? "
            "AND from_node_type = 'CanonicalEntity' ORDER BY from_node_id",
            (tenant_id, evidence_id),
        )
    )
    expected = {x for x in (ev["order_id"], ev["payment_id"]) if x}
    if set(entities) != expected:
        problems.append("MATCHED_BY edges do not match the evidence pair")
    entity_rows = {}
    for entity in entities:
        ids = [
            r[0]
            for r in conn.execute(
                "SELECT from_node_id FROM evidence_edges WHERE tenant_id = ? AND edge_type = "
                "'REPRESENTS' AND to_node_id = ? ORDER BY from_node_id",
                (tenant_id, entity),
            )
        ]
        rows = tuple(r for r in (_source_row(conn, tenant_id, i) for i in ids) if r)
        if not ids or len(rows) != len(ids):
            problems.append(f"entity {entity} has no intact source row")
        entity_rows[entity] = rows
    return ProvenanceTrace(evidence_id, entities, cited, entity_rows, tuple(problems))
