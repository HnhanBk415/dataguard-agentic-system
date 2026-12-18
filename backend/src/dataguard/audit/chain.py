"""Canonical SHA-256 hash-chain builder and tamper verifier for TraceEvent logs (BE-06C)."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime
from typing import Any

from dataguard.core.base import sha256_canonical, utc_now
from dataguard.core.execution import TraceEvent


def _normalize_timestamp(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def compute_trace_event_hash(
    *,
    run_id: str,
    seq: int,
    stage: str,
    event_type: str,
    actor_id: str,
    timestamp: datetime,
    payload: dict[str, Any],
    prev_hash: str | None,
) -> str:
    """Compute canonical event hash matching harness.store.make_trace_event byte-for-byte."""
    ts = _normalize_timestamp(timestamp)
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
    return sha256_canonical(hash_input)


def build_chained_event(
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
    """Create a canonical hash-chained TraceEvent aligned with make_trace_event."""
    ts = _normalize_timestamp(timestamp or utc_now())
    event_hash = compute_trace_event_hash(
        run_id=run_id,
        seq=seq,
        stage=stage,
        event_type=event_type,
        actor_id=actor_id,
        timestamp=ts,
        payload=payload,
        prev_hash=prev_hash,
    )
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


def verify_audit_chain(
    events: list[TraceEvent],
    *,
    expected_head_hash: str | None = None,
) -> tuple[bool, str | None]:
    """Verify sequence continuity, prev_hash links, SHA-256 digests, and receipt anchor."""
    if not events:
        if expected_head_hash is not None:
            return False, "Expected non-empty audit chain for receipt head hash."
        return True, None

    root_run_id = events[0].run_id
    for idx, ev in enumerate(events, start=1):
        if ev.run_id != root_run_id:
            return False, f"Mismatched run_id '{ev.run_id}' at seq {idx}."
        if ev.seq != idx:
            return False, f"Expected sequence {idx}, got {ev.seq}."

        expected_prev = None if idx == 1 else events[idx - 2].event_hash
        if ev.prev_hash != expected_prev:
            return False, f"Broken prev_hash link at seq {idx}."

        recomputed = compute_trace_event_hash(
            run_id=ev.run_id,
            seq=ev.seq,
            stage=ev.stage,
            event_type=ev.event_type,
            actor_id=ev.actor_id,
            timestamp=ev.timestamp,
            payload=ev.payload,
            prev_hash=ev.prev_hash,
        )
        if not ev.event_hash or not hmac.compare_digest(ev.event_hash, recomputed):
            return False, f"Tampered event_hash at seq {idx}."

    if expected_head_hash is not None:
        anchored = any(
            ev.event_hash is not None and hmac.compare_digest(ev.event_hash, expected_head_hash)
            for ev in events
        )
        if not anchored:
            return False, "CommitReceipt audit_head_hash not anchored in chain."

    return True, None
