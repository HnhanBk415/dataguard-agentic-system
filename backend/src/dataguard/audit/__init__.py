"""Tamper-evident SHA-256 hash-chain audit trail and verification (BE-06C)."""

from .chain import build_chained_event, compute_trace_event_hash, verify_audit_chain
from .trail import AuditTrailService, sanitize_audit_payload

__all__ = [
    "AuditTrailService",
    "build_chained_event",
    "compute_trace_event_hash",
    "sanitize_audit_payload",
    "verify_audit_chain",
]
