"""Exact row/field domain diff generator and initial predicate ReadDependency collector (BE3)."""

from __future__ import annotations

import sqlite3
from typing import Any

from dataguard.core.base import sha256_canonical
from dataguard.core.contracts import ResourceFootprint
from dataguard.core.policy_model import TaskScope
from dataguard.core.simulation import ReadDependency, RowChange, RowChangeOp

# Tracked domain tables (mutable + protected tables monitored for unexpected side effects)
TRACKED_DOMAIN_TABLES: tuple[tuple[str, str], ...] = (
    ("orders", "order_id"),
    ("payment_allocations", "allocation_id"),
    ("payment_source_links", "link_id"),
    ("review_cases", "case_id"),
    ("payments", "payment_id"),
    ("source_records", "source_record_id"),
    ("evidence", "evidence_id"),
    ("settlement_records", "settlement_id"),
)

DomainStateSnapshot = dict[str, dict[str, dict[str, Any]]]


def capture_domain_state(conn: sqlite3.Connection, tenant_id: str) -> DomainStateSnapshot:
    """Capture a complete deterministic row-level snapshot of tracked domain tables."""
    snapshot: DomainStateSnapshot = {}
    for table, pk_col in TRACKED_DOMAIN_TABLES:
        rows = conn.execute(
            f"SELECT * FROM {table} WHERE tenant_id = ? ORDER BY {pk_col} ASC",
            (tenant_id,),
        ).fetchall()
        snapshot[table] = {str(r[pk_col]): dict(r) for r in rows}
    return snapshot


def compute_row_changes(
    before_state: DomainStateSnapshot,
    after_state: DomainStateSnapshot,
    *,
    action_id: str | None = None,
    action_attribution: dict[tuple[str, str], str] | None = None,
    declared_tables: set[str] | None = None,
) -> list[RowChange]:
    """Compute exact normalized RowChange list sorted deterministically by (table, pk)."""
    changes: list[RowChange] = []
    all_tables = sorted(set(before_state.keys()) | set(after_state.keys()))

    for table in all_tables:
        before_rows = before_state.get(table, {})
        after_rows = after_state.get(table, {})
        all_pks = sorted(set(before_rows.keys()) | set(after_rows.keys()))
        is_induced = declared_tables is not None and table not in declared_tables

        for pk in all_pks:
            b_row = before_rows.get(pk)
            a_row = after_rows.get(pk)
            owner_action = (
                action_attribution.get((table, pk), action_id)
                if action_attribution is not None
                else action_id
            )

            if b_row is None and a_row is not None:
                changes.append(
                    RowChange(
                        table=table,
                        pk=pk,
                        op=RowChangeOp.INSERT,
                        before=None,
                        after=dict(a_row),
                        changed_fields=sorted(a_row.keys()),
                        induced=is_induced,
                        action_id=owner_action,
                    )
                )
            elif b_row is not None and a_row is None:
                changes.append(
                    RowChange(
                        table=table,
                        pk=pk,
                        op=RowChangeOp.DELETE,
                        before=dict(b_row),
                        after=None,
                        changed_fields=sorted(b_row.keys()),
                        induced=is_induced,
                        action_id=owner_action,
                    )
                )
            elif b_row is not None and a_row is not None and b_row != a_row:
                changed = sorted(
                    k for k in set(b_row.keys()) | set(a_row.keys()) if b_row.get(k) != a_row.get(k)
                )
                changes.append(
                    RowChange(
                        table=table,
                        pk=pk,
                        op=RowChangeOp.UPDATE,
                        before=dict(b_row),
                        after=dict(a_row),
                        changed_fields=changed,
                        induced=is_induced,
                        action_id=owner_action,
                    )
                )

    return changes


def _make_read_dep(
    table: str,
    predicate_key: str,
    pk_col: str,
    rows: list[sqlite3.Row],
) -> ReadDependency:
    dicts = [dict(r) for r in rows]
    record_ids = sorted(str(d[pk_col]) for d in dicts)
    return ReadDependency(
        table=table,
        predicate_key=predicate_key,
        record_ids=record_ids,
        row_count=len(record_ids),
        fingerprint=sha256_canonical(dicts),
    )


def collect_read_dependencies(
    conn: sqlite3.Connection,
    tenant_id: str,
    scope: TaskScope,
    footprints: dict[str, ResourceFootprint],
) -> list[ReadDependency]:
    """Capture predicate-level read dependencies (including empty sets) for drift detection."""
    branches = sorted(scope.branch_ids)
    placeholders = ",".join("?" for _ in branches)
    branch_label = ",".join(branches)
    deps: list[ReadDependency] = []

    # 1. Orders in authorized branch scope
    order_rows = conn.execute(
        f"""
        SELECT * FROM orders
        WHERE tenant_id = ? AND branch_id IN ({placeholders})
        ORDER BY order_id ASC
        """,
        [tenant_id, *branches],
    ).fetchall()
    deps.append(
        _make_read_dep(
            "orders",
            f"orders:tenant={tenant_id}:branches={branch_label}",
            "order_id",
            order_rows,
        )
    )

    # 2. Payments in authorized branch scope
    payment_rows = conn.execute(
        f"""
        SELECT * FROM payments
        WHERE tenant_id = ? AND branch_scope IN ({placeholders})
        ORDER BY payment_id ASC
        """,
        [tenant_id, *branches],
    ).fetchall()
    deps.append(
        _make_read_dep(
            "payments",
            f"payments:tenant={tenant_id}:branches={branch_label}",
            "payment_id",
            payment_rows,
        )
    )

    # 3. Active payment_allocations touching scoped orders or payments (catches phantom inserts)
    scoped_order_ids = sorted(
        {str(r["order_id"]) for r in order_rows}
        | {oid for fp in footprints.values() for oid in fp.order_ids}
    )
    scoped_payment_ids = sorted(
        {str(r["payment_id"]) for r in payment_rows}
        | {pid for fp in footprints.values() for pid in fp.payment_ids}
    )
    if scoped_order_ids or scoped_payment_ids:
        clauses: list[str] = []
        params: list[Any] = [tenant_id]
        if scoped_order_ids:
            o_ph = ",".join("?" for _ in scoped_order_ids)
            clauses.append(f"order_id IN ({o_ph})")
            params.extend(scoped_order_ids)
        if scoped_payment_ids:
            p_ph = ",".join("?" for _ in scoped_payment_ids)
            clauses.append(f"payment_id IN ({p_ph})")
            params.extend(scoped_payment_ids)
        alloc_rows = conn.execute(
            f"""
            SELECT * FROM payment_allocations
            WHERE tenant_id = ? AND ({' OR '.join(clauses)})
            ORDER BY allocation_id ASC
            """,
            params,
        ).fetchall()
    else:
        alloc_rows = []
    deps.append(
        _make_read_dep(
            "payment_allocations",
            f"allocations:tenant={tenant_id}:branches={branch_label}",
            "allocation_id",
            alloc_rows,
        )
    )

    # 4. Open review cases in authorized branch scope
    review_rows = conn.execute(
        f"""
        SELECT * FROM review_cases
        WHERE tenant_id = ? AND branch_id IN ({placeholders})
        ORDER BY case_id ASC
        """,
        [tenant_id, *branches],
    ).fetchall()
    deps.append(
        _make_read_dep(
            "review_cases",
            f"review_cases:tenant={tenant_id}:branches={branch_label}",
            "case_id",
            review_rows,
        )
    )

    # 5. Evidence records for tenant (ordered deterministically)
    ev_rows = conn.execute(
        """
        SELECT * FROM evidence
        WHERE tenant_id = ?
        ORDER BY evidence_id ASC
        """,
        (tenant_id,),
    ).fetchall()
    deps.append(
        _make_read_dep("evidence", f"evidence:tenant={tenant_id}", "evidence_id", ev_rows)
    )

    return deps


__all__ = [
    "TRACKED_DOMAIN_TABLES",
    "DomainStateSnapshot",
    "capture_domain_state",
    "collect_read_dependencies",
    "compute_row_changes",
]
