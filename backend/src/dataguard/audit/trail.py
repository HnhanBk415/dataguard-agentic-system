"""Append-only SQLite hash-chain AuditTrailService and scoped audit reader (BE-06C)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from dataguard.audit.chain import build_chained_event, verify_audit_chain
from dataguard.core.execution import CommitReceipt, RunStatus, TraceEvent
from dataguard.core.policy_model import Principal
from dataguard.core.settings import AppSettings, load_settings
from dataguard.core.simulation import RowChange
from dataguard.db.connection import get_connection

if TYPE_CHECKING:
    from dataguard.api.schemas import RunAuditResponse

_SENSITIVE_KEY_EXACT: frozenset[str] = frozenset(
    {
        "password",
        "password_sha256",
        "session_secret",
        "access_token",
        "refresh_token",
        "api_key",
        "secret_key",
        "private_key",
        "authorization",
    }
)
_SENSITIVE_KEY_PARTS: tuple[str, ...] = (
    "password",
    "session_secret",
    "access_token",
    "api_key",
)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.strip().lower()
    if lowered in _SENSITIVE_KEY_EXACT:
        return True
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _to_json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Enum):
        return _to_json_safe(value.value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, BaseModel):
        return _to_json_safe(value.model_dump(mode="json"))
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                continue
            cleaned[key_str] = _to_json_safe(v)
        return cleaned
    if isinstance(value, (list, tuple, set)):
        return [_to_json_safe(item) for item in value]
    return str(value)


def sanitize_audit_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Strip sensitive credential keys and normalize values to canonical JSON types."""
    sanitized = _to_json_safe(dict(payload))
    if not isinstance(sanitized, dict):
        return {}
    return sanitized


def _insert_audit_row(
    conn: sqlite3.Connection,
    *,
    event: TraceEvent,
    tenant_id: str,
    branch_ids: list[str],
) -> None:
    conn.execute(
        """
        INSERT INTO audit_events (
            event_id, run_id, tenant_id, branch_ids_json, seq, stage,
            event_type, actor_id, timestamp, payload_json, prev_hash, event_hash
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event.event_id,
            event.run_id,
            tenant_id,
            json.dumps(sorted(branch_ids)),
            event.seq,
            event.stage,
            event.event_type,
            event.actor_id,
            event.timestamp.isoformat(),
            json.dumps(event.payload, sort_keys=True),
            event.prev_hash,
            event.event_hash,
        ),
    )


def _row_to_trace_event(row: sqlite3.Row) -> TraceEvent:
    return TraceEvent(
        event_id=str(row["event_id"]),
        run_id=str(row["run_id"]),
        seq=int(row["seq"]),
        stage=str(row["stage"]),
        event_type=str(row["event_type"]),
        actor_id=str(row["actor_id"]),
        timestamp=datetime.fromisoformat(str(row["timestamp"])),
        payload=dict(json.loads(str(row["payload_json"]))),
        prev_hash=str(row["prev_hash"]) if row["prev_hash"] is not None else None,
        event_hash=str(row["event_hash"]),
    )


class AuditTrailService:
    """Persistent append-only hash-chain audit writer and scoped reader."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        settings: AppSettings | None = None,
    ) -> None:
        self._settings = settings or load_settings(db_path=db_path)
        self._db_path = Path(db_path) if db_path is not None else self._settings.resolved_db_path

    def append_event(
        self,
        conn: sqlite3.Connection,
        *,
        run_id: str,
        tenant_id: str,
        branch_ids: list[str],
        stage: str,
        event_type: str,
        actor_id: str,
        payload: dict[str, Any],
        timestamp: datetime | None = None,
    ) -> TraceEvent:
        """Append one hash-chained TraceEvent inside caller's open SQLite transaction."""
        last = conn.execute(
            "SELECT seq, event_hash FROM audit_events "
            "WHERE run_id = ? ORDER BY seq DESC LIMIT 1",
            (run_id,),
        ).fetchone()
        next_seq = 1 if last is None else int(last["seq"]) + 1
        prev_hash = None if last is None else str(last["event_hash"])

        clean_payload = sanitize_audit_payload(payload)
        event = build_chained_event(
            run_id=run_id,
            seq=next_seq,
            stage=stage,
            event_type=event_type,
            actor_id=actor_id,
            payload=clean_payload,
            prev_hash=prev_hash,
            timestamp=timestamp,
        )
        _insert_audit_row(
            conn,
            event=event,
            tenant_id=tenant_id,
            branch_ids=branch_ids,
        )
        return event

    def ingest_prepare_trace(
        self,
        conn: sqlite3.Connection,
        *,
        run_id: str,
        tenant_id: str,
        branch_ids: list[str],
        events: list[TraceEvent],
    ) -> list[TraceEvent]:
        """Idempotently seed prepare-stage TraceEvents before approval/commit events."""
        existing_rows = conn.execute(
            "SELECT * FROM audit_events WHERE run_id = ? ORDER BY seq ASC",
            (run_id,),
        ).fetchall()
        if existing_rows:
            return [_row_to_trace_event(r) for r in existing_rows]

        if not events:
            return []

        if any(ev.run_id != run_id for ev in events):
            raise ValueError(f"Prepare trace contains events not matching run_id '{run_id}'.")

        valid, reason = verify_audit_chain(events)
        if not valid:
            raise ValueError(f"Prepare trace failed hash-chain verification: {reason}")

        for ev in events:
            sanitized = sanitize_audit_payload(ev.payload)
            if sanitized != ev.payload:
                raise ValueError(
                    f"Prepare trace event seq {ev.seq} contains non-canonical or sensitive payload."
                )
            _insert_audit_row(
                conn,
                event=ev,
                tenant_id=tenant_id,
                branch_ids=branch_ids,
            )
        return list(events)

    def get_run_audit(self, principal: Principal, run_id: str) -> RunAuditResponse:
        """Read scoped run audit events, optional CommitReceipt, and verify hash-chain."""
        from dataguard.api.schemas import RunAuditResponse
        from dataguard.execution.approval import ExecutionNotFoundError

        if not self._db_path.exists():
            raise ExecutionNotFoundError("Run not found or outside authorized scope.")

        conn = get_connection(self._db_path, read_only=True)
        try:
            run_row = conn.execute(
                "SELECT tenant_id, branch_ids_json FROM workflow_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run_row is None:
                raise ExecutionNotFoundError("Run not found or outside authorized scope.")

            run_tenant = str(run_row["tenant_id"])
            run_branches = list(json.loads(str(run_row["branch_ids_json"])))
            if principal.tenant_id != run_tenant or not set(run_branches).issubset(
                set(principal.branch_ids)
            ):
                raise ExecutionNotFoundError("Run not found or outside authorized scope.")

            event_rows = conn.execute(
                "SELECT * FROM audit_events WHERE run_id = ? ORDER BY seq ASC",
                (run_id,),
            ).fetchall()
            events = [_row_to_trace_event(row) for row in event_rows]

            receipt_row = conn.execute(
                "SELECT * FROM commit_receipts WHERE run_id = ? ORDER BY rowid DESC LIMIT 1",
                (run_id,),
            ).fetchone()
            receipt: CommitReceipt | None = None
            if receipt_row is not None:
                diff_raw = json.loads(str(receipt_row["committed_diff_json"]))
                receipt = CommitReceipt(
                    receipt_id=str(receipt_row["receipt_id"]),
                    run_id=str(receipt_row["run_id"]),
                    package_hash=str(receipt_row["package_hash"]),
                    idempotency_key=str(receipt_row["idempotency_key"]),
                    committed_by=str(receipt_row["committed_by"]),
                    committed_at=datetime.fromisoformat(str(receipt_row["committed_at"])),
                    data_version_before=int(receipt_row["data_version_before"]),
                    data_version_after=int(receipt_row["data_version_after"]),
                    committed_diff=[RowChange.model_validate(item) for item in diff_raw],
                    status=RunStatus(str(receipt_row["status"])),
                    audit_head_hash=str(receipt_row["audit_head_hash"]),
                )

            chain_valid, _reason = verify_audit_chain(
                events,
                expected_head_hash=receipt.audit_head_hash if receipt is not None else None,
            )
            return RunAuditResponse(
                run_id=run_id,
                chain_valid=chain_valid,
                events=events,
                receipt=receipt,
            )
        finally:
            conn.close()
