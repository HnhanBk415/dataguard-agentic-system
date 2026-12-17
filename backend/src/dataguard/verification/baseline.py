"""Keyed violation comparison against baseline snapshot state (NEW/WORSENED/UNCHANGED/RESOLVED)."""

from __future__ import annotations

from dataguard.core.violation import BaselineDelta, Violation, ViolationCode, ViolationSeverity

ViolationKey = tuple[ViolationCode, str, tuple[str, ...]]


def violation_key(violation: Violation) -> ViolationKey:
    """Stable identity key for comparing a violation across baseline and post-action states."""
    return (
        violation.code,
        violation.rule_id,
        tuple(sorted(set(violation.resource_keys))),
    )


def _index_baseline(baseline: list[Violation]) -> dict[ViolationKey, Violation]:
    indexed: dict[ViolationKey, Violation] = {}
    for v in baseline:
        key = violation_key(v)
        prev = indexed.get(key)
        if prev is None:
            indexed[key] = v
        else:
            prev_mag = prev.magnitude or 0
            curr_mag = v.magnitude or 0
            if curr_mag > prev_mag:
                indexed[key] = v
    return indexed


def compare_violations(
    baseline: list[Violation],
    current: list[Violation],
    *,
    include_resolved: bool = False,
) -> list[Violation]:
    """Compare current violations against baseline, preserving magnitude-based WORSENED detection.

    - Key absent from baseline -> NEW
    - Key present in baseline with strictly larger magnitude -> WORSENED
    - Key present in baseline with equal or smaller magnitude -> UNCHANGED
    - Key present in baseline and absent from current -> RESOLVED (when include_resolved=True)
    """
    base_index = _index_baseline(baseline)
    seen_keys: set[ViolationKey] = set()
    compared: list[Violation] = []

    for v in current:
        key = violation_key(v)
        seen_keys.add(key)
        base_v = base_index.get(key)
        if base_v is None:
            delta = BaselineDelta.NEW
        else:
            base_mag = base_v.magnitude or 0
            curr_mag = v.magnitude or 0
            if curr_mag > base_mag:
                delta = BaselineDelta.WORSENED
            else:
                delta = BaselineDelta.UNCHANGED
        compared.append(v.model_copy(update={"baseline_delta": delta}))

    if include_resolved:
        for key, base_v in base_index.items():
            if key not in seen_keys:
                compared.append(
                    base_v.model_copy(update={"baseline_delta": BaselineDelta.RESOLVED})
                )

    return compared


def is_blocking_violation(
    violation: Violation,
    affected_resource_keys: set[str],
) -> bool:
    """Return True if a compared violation must block verification.

    - Any NEW or WORSENED violation blocks.
    - Any HARD violation on an affected resource blocks even if pre-existing, ensuring
      hard target constraints always hold on touched entities while unrelated pre-existing
      discrepancies remain visible (UNCHANGED) without false failures.
    """
    if violation.baseline_delta in (BaselineDelta.NEW, BaselineDelta.WORSENED):
        return True
    if violation.baseline_delta == BaselineDelta.RESOLVED:
        return False
    if violation.severity == ViolationSeverity.HARD and affected_resource_keys:
        if set(violation.resource_keys) & affected_resource_keys:
            return True
    return False


def filter_blocking_violations(
    compared: list[Violation],
    affected_resource_keys: set[str],
) -> list[Violation]:
    """Return only violations that must fail verification for the given affected resources."""
    return [v for v in compared if is_blocking_violation(v, affected_resource_keys)]


__all__ = [
    "ViolationKey",
    "compare_violations",
    "filter_blocking_violations",
    "is_blocking_violation",
    "violation_key",
]
