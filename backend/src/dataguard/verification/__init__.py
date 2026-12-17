"""Business verification engine: baseline comparison, ALWAYS/AT_END invariants, and verifier."""

from .baseline import (
    ViolationKey,
    compare_violations,
    filter_blocking_violations,
    is_blocking_violation,
    violation_key,
)
from .invariants import (
    ELIGIBLE_ALLOCATION_STATUSES,
    check_always_invariants,
    check_at_end_invariants,
    compute_source_records_digest,
)
from .verifier import BusinessVerifier

__all__ = [
    "BusinessVerifier",
    "ELIGIBLE_ALLOCATION_STATUSES",
    "ViolationKey",
    "check_always_invariants",
    "check_at_end_invariants",
    "compare_violations",
    "compute_source_records_digest",
    "filter_blocking_violations",
    "is_blocking_violation",
    "violation_key",
]
