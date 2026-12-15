"""Run store, canonical trace event chaining, scope isolation, and idempotency checks."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from pydantic import Field

from dataguard.core.base import StrictModel, sha256_canonical, utc_now
from dataguard.core.execution import RunOutcome, RunStatus, TraceEvent, is_valid_run_transition
from dataguard.core.policy_model import Principal, Role


class RunStoreError(RuntimeError):
    """Raised on illegal status transition, idempotency conflict, or missing/out-of-scope run."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class RunRecord(StrictModel):
    """Persisted run envelope tracking scope, idempotency binding, and current outcome."""

    run_id: str = Field(min_length=1)
    parent_run_id: str | None = None
    tenant_id: str = Field(min_length=1)
    branch_ids: list[str] = Field(default_factory=list)
    requester_id: str = Field(min_length=1)
    status: RunStatus
    outcome: RunOutcome
    idempotency_key: str | None = None
    input_hash: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


def make_trace_event(
    *,
    run_id: str,
    seq: int,
    stage: str,
    event_type: str,
    actor_id: str,
    payload: dict[str, Any],
    prev_hash: str | None = None,
    timestamp: datetime | None = None,
) -> TraceEvent:
    """Create a canonical hash-chained TraceEvent for run tracing and audit alignment."""
    ts = timestamp or utc_now()
    hash_input = {
        "run_id": run_id,
        "seq": seq,
        "stage": stage,
        "event_type": event_type,
        "actor_id": actor_id,
        "timestamp": ts.isoformat(),
        "payload": payload,
        "prev_hash": prev_hash,
    }
    event_hash = sha256_canonical(hash_input)
    return TraceEvent(
        event_id=f"EVT-{run_id}-{seq:04d}",
        run_id=run_id,
        seq=seq,
        stage=stage,
        event_type=event_type,
        actor_id=actor_id,
        timestamp=ts,
        payload=payload,
        prev_hash=prev_hash,
        event_hash=event_hash,
    )


class RunStore(Protocol):
    """Run lifecycle persistence protocol (in-memory in S1, SQLite-backed in S2 BE-08)."""

    def lookup_idempotent(
        self,
        principal: Principal,
        idempotency_key: str,
        input_hash: str,
    ) -> RunRecord | None: ...

    def create(self, record: RunRecord) -> RunRecord: ...

    def transition(
        self,
        run_id: str,
        target_status: RunStatus,
        outcome: RunOutcome,
        *,
        branch_ids: list[str] | None = None,
    ) -> RunRecord: ...

    def get_scoped(self, principal: Principal, run_id: str) -> RunRecord: ...


class InMemoryRunStore:
    """Sprint 1 RunStore enforcing strict RunStatus transitions, scope isolation & idempotency."""

    def __init__(self) -> None:
        self._records: dict[str, RunRecord] = {}
        self._idem_index: dict[tuple[str, str, str], str] = {}

    def lookup_idempotent(
        self,
        principal: Principal,
        idempotency_key: str,
        input_hash: str,
    ) -> RunRecord | None:
        key = (principal.tenant_id, principal.user_id, idempotency_key)
        existing_run_id = self._idem_index.get(key)
        if existing_run_id is None:
            return None
        record = self._records[existing_run_id]
        if record.input_hash != input_hash:
            raise RunStoreError(
                "IDEMPOTENCY_CONFLICT",
                "Idempotency-Key was already used with a different request payload.",
            )
        return record

    def create(self, record: RunRecord) -> RunRecord:
        if record.run_id in self._records:
            raise RunStoreError("RUN_EXISTS", f"Run '{record.run_id}' already exists.")
        if record.idempotency_key:
            key = (record.tenant_id, record.requester_id, record.idempotency_key)
            if key in self._idem_index:
                existing = self._records[self._idem_index[key]]
                if existing.input_hash != record.input_hash:
                    raise RunStoreError(
                        "IDEMPOTENCY_CONFLICT",
                        "Idempotency-Key was already used with a different request payload.",
                    )
                return existing
            self._idem_index[key] = record.run_id
        self._records[record.run_id] = record
        return record

    def transition(
        self,
        run_id: str,
        target_status: RunStatus,
        outcome: RunOutcome,
        *,
        branch_ids: list[str] | None = None,
    ) -> RunRecord:
        current = self._records.get(run_id)
        if current is None:
            raise RunStoreError("RUN_NOT_FOUND", f"Run '{run_id}' was not found.")
        if current.status != target_status and not is_valid_run_transition(
            current.status, target_status
        ):
            raise RunStoreError(
                "ILLEGAL_TRANSITION",
                f"Illegal run transition: {current.status.value} -> {target_status.value}.",
            )
        update_fields: dict[str, Any] = {
            "status": target_status,
            "outcome": outcome,
            "updated_at": utc_now(),
        }
        if branch_ids is not None:
            update_fields["branch_ids"] = list(branch_ids)
        updated = current.model_copy(update=update_fields)
        self._records[run_id] = updated
        return updated

    def get_scoped(self, principal: Principal, run_id: str) -> RunRecord:
        record = self._records.get(run_id)
        if record is None or record.tenant_id != principal.tenant_id:
            raise RunStoreError("RUN_NOT_FOUND", "Run not found or outside authorized scope.")
        # Out-of-scope branches behave identically to 404 (no resource existence leak)
        if record.branch_ids:
            if not set(record.branch_ids).issubset(set(principal.branch_ids)):
                raise RunStoreError("RUN_NOT_FOUND", "Run not found or outside authorized scope.")
        elif record.requester_id != principal.user_id and Role.ADMIN not in principal.roles:
            raise RunStoreError("RUN_NOT_FOUND", "Run not found or outside authorized scope.")
        return record
