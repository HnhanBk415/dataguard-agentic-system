"""Exact domain diff, predicate ReadDependency collector, and drift revalidation (BE3)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from dataguard.core.base import sha256_canonical
from dataguard.core.contracts import ResourceFootprint
from dataguard.core.policy_model import TaskScope
from dataguard.core.simulation import ReadDependency, RowChange, RowChangeOp, SimulationResult
from dataguard.db.connection import get_db_identity

# Tracked domain tables (mutable + protected tables monitored for unexpected side effects)
TRACKED_DOMAIN_TABLES: tuple[tuple[str, str], ...] = (
    ("orders", "order_id"),
    ("payment_allocations", "allocation_id"),
    ("payment_source_links", "link_id"),
    ("payment_duplicate_flags", "flag_id"),
    ("review_cases", "case_id"),
    ("payments", "payment_id"),
    ("source_records", "source_record_id"),
    ("evidence", "evidence_id"),
    ("settlement_records", "settlement_id"),
)

DomainStateSnapshot = dict[str, dict[str, dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class DriftItem:
    """Single detected drift discrepancy between pinned simulation baseline and live DB."""

    kind: str  # GLOBAL_DATA_VERSION_CHANGED | PHANTOM_INSERT | PHANTOM_DELETE | ROW_MODIFIED
    table: str
    predicate_key: str
    added_ids: list[str]
    removed_ids: list[str]
    detail: str


@dataclass(frozen=True, slots=True)
class DriftReport:
    """Result of revalidating read dependencies and global data_version inside a transaction."""

    drifted: bool
    expected_data_version: int | None
    actual_data_version: int
    items: list[DriftItem]


def capture_domain_state(conn: sqlite3.Connection, tenant_id: str) -> DomainStateSnapshot:
    """Capture a complete deterministic row-level snapshot of tracked domain tables."""
    existing = {
        str(r[0])
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    snapshot: DomainStateSnapshot = {}
    for table, pk_col in TRACKED_DOMAIN_TABLES:
        if table not in existing:
            snapshot[table] = {}
            continue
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
    rows: list[sqlite3.Row] | list[dict[str, Any]],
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
    """Capture complete predicate-level read dependencies (including empty sets) for drift checks.

    Tracks:
    1. system_state global data_version
    2. orders in authorized branch scope
    3. payments in authorized branch scope
    4. payment_allocations touching scoped orders/payments (catches phantom inserts/deletes)
    5. payment_source_links touching scoped payments
    6. review_cases in authorized branch scope
    7. evidence whose branch_scope intersects authorized scope
    8. settlement_records touching scoped orders/payments
    """
    branches = sorted(scope.branch_ids)
    branch_set = set(branches)
    placeholders = ",".join("?" for _ in branches)
    branch_label = ",".join(branches)
    deps: list[ReadDependency] = []

    # 1. Global data_version in system_state
    state_rows = conn.execute(
        "SELECT id, db_id, data_version, schema_version FROM system_state WHERE id = 1"
    ).fetchall()
    deps.append(_make_read_dep("system_state", "system_state:global_version", "id", state_rows))

    # 2. Orders in authorized branch scope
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

    # 3. Payments in authorized branch scope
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

    scoped_order_ids = sorted(
        {str(r["order_id"]) for r in order_rows}
        | {oid for fp in footprints.values() for oid in fp.order_ids}
    )
    scoped_payment_ids = sorted(
        {str(r["payment_id"]) for r in payment_rows}
        | {pid for fp in footprints.values() for pid in fp.payment_ids}
    )

    # 4. Payment allocations touching scoped orders or payments (empty set still tracked)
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
            WHERE tenant_id = ? AND ({" OR ".join(clauses)})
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

    # 5. Payment source links touching scoped payments
    if scoped_payment_ids:
        p_ph = ",".join("?" for _ in scoped_payment_ids)
        link_rows = conn.execute(
            f"""
            SELECT * FROM payment_source_links
            WHERE tenant_id = ? AND payment_id IN ({p_ph})
            ORDER BY link_id ASC
            """,
            [tenant_id, *scoped_payment_ids],
        ).fetchall()
    else:
        link_rows = []
    deps.append(
        _make_read_dep(
            "payment_source_links",
            f"payment_source_links:tenant={tenant_id}:branches={branch_label}",
            "link_id",
            link_rows,
        )
    )

    # 6. Review cases in authorized branch scope (catches phantom open reviews)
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

    # 7. Evidence records scoped to authorized branches
    raw_ev_rows = conn.execute(
        """
        SELECT * FROM evidence
        WHERE tenant_id = ?
        ORDER BY evidence_id ASC
        """,
        (tenant_id,),
    ).fetchall()
    scoped_ev_rows: list[dict[str, Any]] = []
    for row in raw_ev_rows:
        try:
            ev_branches = set(json.loads(str(row["branch_scope_json"])))
        except json.JSONDecodeError:
            ev_branches = set()
        if ev_branches and ev_branches.issubset(branch_set):
            scoped_ev_rows.append(dict(row))
    deps.append(
        _make_read_dep(
            "evidence",
            f"evidence:tenant={tenant_id}:branches={branch_label}",
            "evidence_id",
            scoped_ev_rows,
        )
    )

    # 8. Settlement records touching scoped orders or payments
    if scoped_order_ids or scoped_payment_ids:
        s_clauses: list[str] = []
        s_params: list[Any] = [tenant_id]
        if scoped_order_ids:
            o_ph = ",".join("?" for _ in scoped_order_ids)
            s_clauses.append(f"order_id IN ({o_ph})")
            s_params.extend(scoped_order_ids)
        if scoped_payment_ids:
            p_ph = ",".join("?" for _ in scoped_payment_ids)
            s_clauses.append(f"payment_id IN ({p_ph})")
            s_params.extend(scoped_payment_ids)
        stl_rows = conn.execute(
            f"""
            SELECT * FROM settlement_records
            WHERE tenant_id = ? AND ({" OR ".join(s_clauses)})
            ORDER BY settlement_id ASC
            """,
            s_params,
        ).fetchall()
    else:
        stl_rows = []
    deps.append(
        _make_read_dep(
            "settlement_records",
            f"settlement_records:tenant={tenant_id}:branches={branch_label}",
            "settlement_id",
            stl_rows,
        )
    )

    return deps


def revalidate_read_dependencies(
    conn: sqlite3.Connection,
    tenant_id: str,
    scope: TaskScope,
    footprints: dict[str, ResourceFootprint],
    expected_deps: list[ReadDependency],
    *,
    expected_data_version: int | None = None,
) -> DriftReport:
    """Recompute live predicate dependencies under caller's transaction lock and detect drift.

    Detects:
    - Global data_version changes
    - Phantom inserts (including 0 -> N transitions)
    - Phantom deletes (N -> N-k transitions)
    - In-place row updates (same record_ids, changed content fingerprint)
    """
    identity = get_db_identity(conn)
    actual_data_version = int(identity.get("data_version", 0))
    items: list[DriftItem] = []

    if expected_data_version is not None and actual_data_version != expected_data_version:
        items.append(
            DriftItem(
                kind="GLOBAL_DATA_VERSION_CHANGED",
                table="system_state",
                predicate_key="system_state:global_version",
                added_ids=[],
                removed_ids=[],
                detail=(
                    f"Global data_version drifted from {expected_data_version} "
                    f"to {actual_data_version}."
                ),
            )
        )

    live_deps = collect_read_dependencies(conn, tenant_id, scope, footprints)
    live_by_key = {d.predicate_key: d for d in live_deps}

    for exp in expected_deps:
        live = live_by_key.get(exp.predicate_key)
        if live is None:
            items.append(
                DriftItem(
                    kind="PHANTOM_DELETE",
                    table=exp.table,
                    predicate_key=exp.predicate_key,
                    added_ids=[],
                    removed_ids=list(exp.record_ids),
                    detail=f"Expected predicate '{exp.predicate_key}' missing in live DB.",
                )
            )
            continue

        if live.fingerprint == exp.fingerprint and live.record_ids == exp.record_ids:
            continue

        exp_set = set(exp.record_ids)
        live_set = set(live.record_ids)
        added = sorted(live_set - exp_set)
        removed = sorted(exp_set - live_set)

        if added:
            items.append(
                DriftItem(
                    kind="PHANTOM_INSERT",
                    table=exp.table,
                    predicate_key=exp.predicate_key,
                    added_ids=added,
                    removed_ids=[],
                    detail=(
                        f"Phantom insert detected on '{exp.table}': "
                        f"{len(added)} new row(s) appeared."
                    ),
                )
            )
        if removed:
            items.append(
                DriftItem(
                    kind="PHANTOM_DELETE",
                    table=exp.table,
                    predicate_key=exp.predicate_key,
                    added_ids=[],
                    removed_ids=removed,
                    detail=(
                        f"Phantom delete detected on '{exp.table}': "
                        f"{len(removed)} row(s) disappeared."
                    ),
                )
            )
        if not added and not removed and live.fingerprint != exp.fingerprint:
            items.append(
                DriftItem(
                    kind="ROW_MODIFIED",
                    table=exp.table,
                    predicate_key=exp.predicate_key,
                    added_ids=[],
                    removed_ids=[],
                    detail=f"Existing row(s) modified in '{exp.table}' since simulation.",
                )
            )

    return DriftReport(
        drifted=len(items) > 0,
        expected_data_version=expected_data_version,
        actual_data_version=actual_data_version,
        items=items,
    )


def verify_exact_diff_match(
    predicted_diff: list[RowChange],
    actual_diff: list[RowChange],
) -> tuple[bool, list[str]]:
    """Compare predicted simulation diff against actual transactional commit diff.

    Returns (matched, mismatches). BE2 rolls back commit whenever matched is False.
    """
    pred_canonical = [c.model_dump(mode="json") for c in predicted_diff]
    act_canonical = [c.model_dump(mode="json") for c in actual_diff]
    if pred_canonical == act_canonical:
        return True, []

    mismatches: list[str] = []
    pred_map = {(c.table, c.pk): c for c in predicted_diff}
    act_map = {(c.table, c.pk): c for c in actual_diff}

    for key in sorted(set(pred_map.keys()) | set(act_map.keys())):
        p_item = pred_map.get(key)
        a_item = act_map.get(key)
        if p_item is None:
            mismatches.append(f"Unexpected actual row change on {key[0]}:{key[1]}")
        elif a_item is None:
            mismatches.append(f"Missing expected row change on {key[0]}:{key[1]}")
        elif p_item.model_dump(mode="json") != a_item.model_dump(mode="json"):
            mismatches.append(f"Row change mismatch on {key[0]}:{key[1]}")

    return False, mismatches


def export_simulation_snapshot_bundle(result: SimulationResult) -> dict[str, Any]:
    """Export canonical snapshot, read_set, and diff bundle for BE2 approval packaging."""
    return {
        "plan_id": result.plan_id,
        "revision": result.revision,
        "verified": result.verified,
        "diff_type": result.diff_type.value,
        "snapshot_id": result.snapshot_id,
        "data_version": result.data_version,
        "simulated_at": result.simulated_at.isoformat(),
        "read_dependencies": [d.model_dump(mode="json") for d in result.read_dependencies],
        "diff": [c.model_dump(mode="json") for c in result.diff],
        "resource_footprints": {
            k: v.model_dump(mode="json") for k, v in sorted(result.resource_footprints.items())
        },
    }


__all__ = [
    "TRACKED_DOMAIN_TABLES",
    "DomainStateSnapshot",
    "DriftItem",
    "DriftReport",
    "capture_domain_state",
    "collect_read_dependencies",
    "compute_row_changes",
    "export_simulation_snapshot_bundle",
    "revalidate_read_dependencies",
    "verify_exact_diff_match",
]
