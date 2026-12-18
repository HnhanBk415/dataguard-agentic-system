"""Durable workflow run storage for the execution harness."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from dataguard.core.base import utc_now
from dataguard.core.execution import RunOutcome, RunStatus, is_valid_run_transition
from dataguard.core.policy_model import Principal, Role
from dataguard.db.connection import get_connection
from dataguard.harness.store import RunRecord, RunStoreError


def _record(row: sqlite3.Row) -> RunRecord:
    return RunRecord(
        run_id=row["run_id"],
        parent_run_id=row["parent_run_id"],
        tenant_id=row["tenant_id"],
        branch_ids=json.loads(row["branch_ids_json"]),
        requester_id=row["requester_id"],
        status=RunStatus(row["status"]),
        outcome=RunOutcome.model_validate_json(row["outcome_json"]),
        idempotency_key=row["idempotency_key"],
        input_hash=row["input_hash"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _lookup(
    conn: sqlite3.Connection,
    tenant_id: str,
    requester_id: str,
    key: str,
    input_hash: str | None,
) -> RunRecord | None:
    row = conn.execute(
        """SELECT * FROM workflow_runs
           WHERE tenant_id = ? AND requester_id = ? AND idempotency_key = ?""",
        (tenant_id, requester_id, key),
    ).fetchone()
    if row is None:
        return None
    if row["input_hash"] != input_hash:
        raise RunStoreError(
            "IDEMPOTENCY_CONFLICT",
            "Idempotency-Key was already used with a different request payload.",
        )
    return _record(row)


def _require_scope(record: RunRecord, principal: Principal) -> None:
    if record.branch_ids:
        allowed = set(record.branch_ids).issubset(principal.branch_ids)
    else:
        allowed = record.requester_id == principal.user_id or Role.ADMIN in principal.roles
    if record.tenant_id != principal.tenant_id or not allowed:
        raise RunStoreError("RUN_NOT_FOUND", "Run not found or outside authorized scope.")


class SqliteRunStore:
    """Use the same run rows as the approval, commit, diff, and audit services."""

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = Path(db_path)

    def list_scoped(
        self,
        principal: Principal,
        *,
        mine: bool,
        status: RunStatus | None,
        cursor: str | None,
        limit: int,
    ) -> list[sqlite3.Row]:
        """Filter before paging. The cursor is anchored only to an accessible run."""
        with closing(get_connection(self._db_path, read_only=True)) as conn:
            return conn.execute(
                """
                WITH scoped AS (
                    SELECT run_id, status, requester_id, created_at, outcome_json
                    FROM workflow_runs
                    WHERE tenant_id = :tenant
                      AND (:mine = 0 OR requester_id = :user)
                      AND (:status IS NULL OR status = :status)
                      AND json_array_length(branch_ids_json) > 0
                      AND NOT EXISTS (
                          SELECT 1 FROM json_each(branch_ids_json) AS branch
                          WHERE branch.value NOT IN (SELECT value FROM json_each(:branches))
                      )
                )
                SELECT run_id, status, requester_id, created_at, outcome_json,
                       json_array_length(outcome_json, '$.diff') AS change_count
                FROM scoped
                WHERE :cursor IS NULL OR (created_at, run_id) < (
                    SELECT created_at, run_id FROM scoped WHERE run_id = :cursor
                )
                ORDER BY created_at DESC, run_id DESC
                LIMIT :limit
                """,
                {
                    "tenant": principal.tenant_id,
                    "user": principal.user_id,
                    "branches": json.dumps(principal.branch_ids),
                    "mine": mine,
                    "status": status.value if status else None,
                    "cursor": cursor,
                    "limit": limit,
                },
            ).fetchall()

    def lookup_idempotent(
        self, principal: Principal, idempotency_key: str, input_hash: str
    ) -> RunRecord | None:
        with closing(get_connection(self._db_path, read_only=True)) as conn:
            record = _lookup(
                conn, principal.tenant_id, principal.user_id, idempotency_key, input_hash
            )
        if record is not None:
            _require_scope(record, principal)
        return record

    def create(self, record: RunRecord) -> RunRecord:
        with closing(get_connection(self._db_path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if record.idempotency_key:
                existing = _lookup(
                    conn,
                    record.tenant_id,
                    record.requester_id,
                    record.idempotency_key,
                    record.input_hash,
                )
                if existing is not None:
                    return existing
            conn.execute(
                """INSERT INTO workflow_runs (
                       run_id, parent_run_id, tenant_id, branch_ids_json, requester_id,
                       status, revision, outcome_json, idempotency_key, input_hash,
                       created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record.run_id,
                    record.parent_run_id,
                    record.tenant_id,
                    json.dumps(record.branch_ids),
                    record.requester_id,
                    record.status.value,
                    record.outcome.revision,
                    record.outcome.model_dump_json(),
                    record.idempotency_key,
                    record.input_hash,
                    record.created_at.isoformat(),
                    record.updated_at.isoformat(),
                ),
            )
        return record

    def save_inputs(self, run_id: str, payload: dict, snapshot: dict) -> None:
        with closing(get_connection(self._db_path)) as conn, conn:
            conn.execute(
                "INSERT INTO run_inputs VALUES (?,?,?)",
                (run_id, json.dumps(payload), json.dumps(snapshot)),
            )

    def save_revision(self, run_id, plan, decision, simulation) -> None:
        with closing(get_connection(self._db_path)) as conn, conn:
            conn.execute(
                "INSERT INTO run_revisions VALUES (?,?,?,?,?)",
                (
                    run_id,
                    plan.revision,
                    plan.model_dump_json(),
                    decision.model_dump_json(),
                    simulation.model_dump_json() if simulation else None,
                ),
            )

    def transition(
        self,
        run_id: str,
        target_status: RunStatus,
        outcome: RunOutcome,
        *,
        branch_ids: list[str] | None = None,
    ) -> RunRecord:
        if outcome.run_id != run_id or outcome.status != target_status:
            raise ValueError("Run outcome does not match the transition.")
        with closing(get_connection(self._db_path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM workflow_runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise RunStoreError("RUN_NOT_FOUND", "Run not found.")
            current = _record(row)
            if current.status != target_status and not is_valid_run_transition(
                current.status, target_status
            ):
                raise RunStoreError("ILLEGAL_TRANSITION", "Run status does not permit transition.")
            outcome.parent_run_id = current.parent_run_id
            branches = current.branch_ids if branch_ids is None else branch_ids
            now = utc_now()
            conn.execute(
                """UPDATE workflow_runs
                   SET status = ?, revision = ?, outcome_json = ?, branch_ids_json = ?,
                       updated_at = ?
                   WHERE run_id = ?""",
                (
                    target_status.value,
                    outcome.revision,
                    outcome.model_dump_json(),
                    json.dumps(branches),
                    now.isoformat(),
                    run_id,
                ),
            )
        return current.model_copy(
            update={
                "status": target_status,
                "outcome": outcome,
                "branch_ids": branches,
                "updated_at": now,
            }
        )

    def get_scoped(self, principal: Principal, run_id: str) -> RunRecord:
        with closing(get_connection(self._db_path, read_only=True)) as conn:
            row = conn.execute("SELECT * FROM workflow_runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise RunStoreError("RUN_NOT_FOUND", "Run not found or outside authorized scope.")
        record = _record(row)
        _require_scope(record, principal)
        return record
