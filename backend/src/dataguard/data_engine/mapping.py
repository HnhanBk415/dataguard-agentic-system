"""Deterministic, untrusted schema proposals and confirmed-mapping validation.

This module does not read source data or grant authority. The caller supplies a
schema already scoped to the principal. Confirmation and persistence require the
import service to establish source version and authorization first.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

Entity = Literal["orders", "payments", "settlement_records"]

# Each name is a known header, not an inference from source values. Names shared
# between entities are scoped by the caller's explicit entity selection.
_ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "orders": {
        "order_id": ("order_id", "ma_don_hang", "ord_code"),
        "branch_id": ("branch_id", "ma_chi_nhanh", "store_cd"),
        "order_date": ("order_date", "ngay_ban", "created_ts"),
        "amount_vnd": ("amount_vnd", "tong_tien_vnd", "gross_amt"),
        "currency": ("currency", "don_vi_tien", "ccy"),
        "payment_status": ("payment_status", "trang_thai_tt", "pay_sts"),
    },
    "payments": {
        "provider_id": ("provider_id", "ngan_hang", "gw_id"),
        "provider_txn_id": ("provider_txn_id", "ma_giao_dich", "ext_ref"),
        "branch_scope": ("branch_scope", "chi_nhanh", "store_cd"),
        "amount_vnd": ("amount_vnd", "so_tien", "net_amt"),
        "currency": ("currency", "loai_tien", "ccy"),
        "effective_status": ("effective_status", "status", "tinh_trang", "txn_state"),
        "occurred_at": ("occurred_at", "thoi_gian_gd", "posted_ts"),
        "reference_note": ("reference_note", "noi_dung", "memo"),
    },
    "settlement_records": {
        "settlement_ref": ("settlement_ref", "ma_bang_ke", "alloc_ref"),
        "provider_txn_id": ("provider_txn_id", "ma_giao_dich", "ext_ref"),
        "order_id": ("order_id", "ma_don_hang", "ord_code"),
        "amount_vnd": ("amount_vnd", "allocated_amount_vnd", "so_tien_phan_bo", "alloc_amt"),
        "branch_id": ("branch_id", "chi_nhanh", "store_cd"),
    },
}
_OPTIONAL = {"payments": frozenset({"reference_note"})}


class MappingError(ValueError):
    """Invalid schema or mapping, without echoing potentially sensitive headers."""


@dataclass(frozen=True, slots=True)
class ColumnProposal:
    canonical_field: str
    source_column: str
    confidence: float
    ambiguous: bool


@dataclass(frozen=True, slots=True)
class SchemaProposal:
    detected_columns: tuple[str, ...]
    proposed_mapping: tuple[ColumnProposal, ...]
    missing_fields: tuple[str, ...]
    ambiguous_fields: tuple[str, ...]


def _header_key(header: str) -> str:
    # Normalize formatting only; retain Vietnamese characters and original output.
    normalized = unicodedata.normalize("NFC", header).strip().casefold()
    return re.sub(r"[\s-]+", "_", normalized)


def _validate_columns(columns: Sequence[str]) -> tuple[str, ...]:
    if isinstance(columns, (str, bytes)) or any(
        not isinstance(column, str) or not column.strip() for column in columns
    ):
        raise MappingError("invalid source columns")
    result = tuple(columns)
    if len(result) != len(set(result)):
        raise MappingError("duplicate source columns")
    return result


def _fields(entity: Entity) -> dict[str, tuple[str, ...]]:
    try:
        return _ALIASES[entity]
    except KeyError as exc:
        raise MappingError("unsupported entity") from exc


def branch_columns(columns: Sequence[str]) -> tuple[str, ...]:
    """Headers naming a branch for any entity. Used to scope intake, never to map."""
    names = {
        name
        for fields in _ALIASES.values()
        for field_name, aliases in fields.items()
        if field_name in {"branch_id", "branch_scope"}
        for name in aliases
    }
    return tuple(column for column in _validate_columns(columns) if _header_key(column) in names)


def propose_mapping(columns: Sequence[str], entity: Entity) -> SchemaProposal:
    """Propose every recognized candidate; ambiguity is never auto-resolved."""
    columns = _validate_columns(columns)
    aliases = _fields(entity)
    candidates = {
        field: tuple(column for column in columns if _header_key(column) in names)
        for field, names in aliases.items()
    }
    source_counts = Counter(column for matches in candidates.values() for column in matches)
    ambiguous = tuple(
        field
        for field, matches in candidates.items()
        if len(matches) > 1 or any(source_counts[column] > 1 for column in matches)
    )
    missing = tuple(
        field
        for field, matches in candidates.items()
        if not matches and field not in _OPTIONAL.get(entity, ())
    )
    proposals = tuple(
        ColumnProposal(
            field, column, 1.0 if _header_key(column) == field else 0.8, field in ambiguous
        )
        for field, matches in candidates.items()
        for column in matches
    )
    return SchemaProposal(columns, proposals, missing, ambiguous)


def validate_mapping(
    columns: Sequence[str], entity: Entity, mapping: Mapping[str, str]
) -> dict[str, str]:
    """Validate canonical -> source columns; no proposal is implicitly confirmed."""
    available = _validate_columns(columns)
    fields = _fields(entity)
    if not isinstance(mapping, Mapping):
        raise MappingError("invalid mapping")
    required = set(fields) - _OPTIONAL.get(entity, frozenset())
    if not required.issubset(mapping) or set(mapping) - set(fields):
        raise MappingError("missing or unknown canonical fields")
    selected = tuple(mapping.values())
    if any(not isinstance(column, str) or column not in available for column in selected):
        raise MappingError("mapped source column does not exist")
    if len(selected) != len(set(selected)):
        raise MappingError("source column mapped more than once")
    return dict(mapping)
