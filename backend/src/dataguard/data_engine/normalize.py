"""Normalize mapped source rows without modifying them or writing to the database."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from .fingerprint import payment_identity

Entity = Literal["orders", "payments", "settlement_records"]
_FIELDS = {
    "orders": ("order_id", "branch_id", "order_date", "amount_vnd", "currency", "payment_status"),
    "payments": (
        "provider_id",
        "provider_txn_id",
        "branch_scope",
        "amount_vnd",
        "currency",
        "effective_status",
        "occurred_at",
    ),
    "settlement_records": (
        "settlement_ref",
        "provider_txn_id",
        "order_id",
        "amount_vnd",
        "branch_id",
    ),
}
_STATUSES = {
    "payment_status": {"Pending", "Partial", "Paid", "Review", "Reversed"},
    "effective_status": {"Confirmed", "Pending", "Reversed"},
}


class NormalizationError(ValueError):
    """A field-specific validation error that does not expose source values."""

    def __init__(self, field: str, code: str) -> None:
        self.field = field
        self.code = code
        super().__init__(f"{field}: {code}")


def normalize_id(value: str) -> str:
    """Preserve identifier case and internal characters; never guess equivalent IDs."""
    if not isinstance(value, str):
        raise ValueError("invalid identifier")
    result = unicodedata.normalize("NFC", value).strip()
    if not result or any(unicodedata.category(char).startswith("C") for char in result):
        raise ValueError("invalid identifier")
    return result


def normalize_amount(value: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+", value.strip()):
        raise ValueError("expected whole VND")
    amount = int(value.strip())
    if amount > 2**63 - 1:
        raise ValueError("amount out of range")
    return amount


def normalize_timestamp(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.strip())
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("timezone required")
        return parsed.astimezone(UTC).isoformat()
    except (AttributeError, OverflowError, ValueError) as exc:
        raise ValueError("invalid timezone-aware timestamp") from exc


def normalize_row(
    values: Mapping[str, str],
    entity: Entity,
    mapping: Mapping[str, str],
    *,
    known_branches: Iterable[str],
) -> dict[str, str | int]:
    """Convert one row using a confirmed canonical-field to source-column mapping."""
    if entity not in _FIELDS:
        raise ValueError("unsupported entity")
    fields = _FIELDS[entity]
    if set(mapping) - set(fields) - {"reference_note"}:
        raise ValueError("unknown canonical mapping field")
    if not set(fields).issubset(mapping) or len(set(mapping.values())) != len(mapping):
        raise ValueError("incomplete or duplicate column mapping")
    branches = {normalize_id(branch) for branch in known_branches}
    result: dict[str, str | int] = {}
    for field in fields:
        try:
            raw = values[mapping[field]]
            if field == "amount_vnd":
                value: str | int = normalize_amount(raw)
                if entity == "settlement_records" and value == 0:
                    raise ValueError("settlement amount must be positive")
            elif field in {"occurred_at", "order_date"}:
                value = normalize_timestamp(raw)
            else:
                value = normalize_id(raw)
                if field in {"branch_id", "branch_scope"} and value not in branches:
                    raise ValueError("unknown branch")
                if field == "currency" and value != "VND":
                    raise ValueError("unsupported currency")
                if field in _STATUSES and value not in _STATUSES[field]:
                    raise ValueError("invalid status")
            result[field] = value
        except (KeyError, TypeError, ValueError) as exc:
            raise NormalizationError(field, "INVALID_OR_MISSING") from exc
    return result


@dataclass(frozen=True)
class PaymentCandidate:
    """A canonical payment and caller-owned row references representing it."""

    values: Mapping[str, str | int]
    row_refs: tuple[object, ...]


@dataclass(frozen=True)
class PaymentConflict:
    identity: tuple[str, str, str]
    row_refs: tuple[object, ...]


def deduplicate_payments(
    tenant_id: str, rows: Iterable[tuple[object, Mapping[str, str | int]]]
) -> tuple[list[PaymentCandidate], list[PaymentConflict]]:
    """Group matching facts; quarantine every row of a conflicting identity."""
    grouped: dict[tuple[str, str, str], list[tuple[object, Mapping[str, str | int]]]] = {}
    for ref, values in rows:
        key = payment_identity(
            tenant_id, str(values["provider_id"]), str(values["provider_txn_id"])
        )
        grouped.setdefault(key, []).append((ref, values))
    candidates, conflicts = [], []
    for key, group in grouped.items():
        refs = tuple(ref for ref, _ in group)
        first = group[0][1]
        if any(
            any(row[field] != first[field] for field in _FIELDS["payments"]) for _, row in group[1:]
        ):
            conflicts.append(PaymentConflict(key, refs))
        else:
            candidates.append(PaymentCandidate(dict(first), refs))
    return candidates, conflicts
