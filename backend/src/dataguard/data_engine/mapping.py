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
        "order_id": (
            "order_id", "ma_don_hang", "ord_code", "ma_don", "so_don_hang", "ma_hoa_don",
        ),
        "branch_id": (
            "branch_id", "ma_chi_nhanh", "store_cd", "chi_nhanh", "ma_cua_hang", "cua_hang",
        ),
        "order_date": (
            "order_date", "ngay_ban", "created_ts", "ngay_dat", "ngay_dat_hang", "ngay_don_hang",
            "ngay_tao",
        ),
        "amount_vnd": (
            "amount_vnd", "tong_tien_vnd", "gross_amt", "tong_tien", "so_tien", "so_tien_vnd",
            "thanh_tien",
        ),
        "currency": (
            "currency", "don_vi_tien", "ccy", "loai_tien", "tien_te",
        ),
        "payment_status": (
            "payment_status", "trang_thai_tt", "pay_sts", "trang_thai", "trang_thai_thanh_toan",
            "tinh_trang", "tinh_trang_thanh_toan",
        ),
    },
    "payments": {
        "provider_id": (
            "provider_id", "ngan_hang", "gw_id", "nha_cung_cap", "cong_thanh_toan",
        ),
        "provider_txn_id": (
            "provider_txn_id", "ma_giao_dich", "ext_ref", "ma_gd", "so_giao_dich",
        ),
        "branch_scope": (
            "branch_scope", "chi_nhanh", "store_cd", "ma_chi_nhanh", "ma_cua_hang", "cua_hang",
        ),
        "amount_vnd": (
            "amount_vnd", "so_tien", "net_amt", "so_tien_vnd", "so_tien_gd",
        ),
        "currency": (
            "currency", "loai_tien", "ccy", "don_vi_tien", "tien_te",
        ),
        "effective_status": (
            "effective_status", "status", "tinh_trang", "txn_state", "trang_thai",
            "trang_thai_gd",
        ),
        "occurred_at": (
            "occurred_at", "thoi_gian_gd", "posted_ts", "ngay_giao_dich", "ngay_gd",
            "thoi_gian_giao_dich",
        ),
        "reference_note": (
            "reference_note", "noi_dung", "memo", "dien_giai", "noi_dung_giao_dich",
        ),
    },
    "settlement_records": {
        "settlement_ref": (
            "settlement_ref", "ma_bang_ke", "alloc_ref", "ma_quyet_toan", "so_bang_ke",
        ),
        "provider_txn_id": (
            "provider_txn_id", "ma_giao_dich", "ext_ref", "ma_gd", "so_giao_dich",
        ),
        "order_id": (
            "order_id", "ma_don_hang", "ord_code", "ma_don", "so_don_hang",
        ),
        "amount_vnd": (
            "amount_vnd", "allocated_amount_vnd", "so_tien_phan_bo", "alloc_amt",
            "so_tien_phan_bo_vnd", "so_tien",
        ),
        "branch_id": (
            "branch_id", "chi_nhanh", "store_cd", "ma_chi_nhanh", "ma_cua_hang", "cua_hang",
        ),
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


def plain_key(text: str) -> str:
    """Comparison key only: "Số tiền (VND)" -> "so_tien_vnd". Originals are never replaced."""
    folded = unicodedata.normalize("NFD", text.strip().casefold()).replace("đ", "d")
    bare = "".join(c for c in folded if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", "_", bare).strip("_")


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


def canonical_fields(entity: Entity) -> tuple[str, ...]:
    return tuple(_fields(entity))


def recognized_columns(columns: Sequence[str]) -> int:
    """Most fields any single entity recognizes; 0 means the table is about something else."""
    keys = {plain_key(column) for column in columns}
    return max(
        sum(1 for names in fields.values() if keys.intersection(names))
        for fields in _ALIASES.values()
    )


def branch_columns(columns: Sequence[str]) -> tuple[str, ...]:
    """Headers naming a branch for any entity. Used to scope intake, never to map."""
    names = {
        name
        for fields in _ALIASES.values()
        for field_name, aliases in fields.items()
        if field_name in {"branch_id", "branch_scope"}
        for name in aliases
    }
    return tuple(column for column in _validate_columns(columns) if plain_key(column) in names)


def propose_mapping(columns: Sequence[str], entity: Entity) -> SchemaProposal:
    """Propose every recognized candidate; ambiguity is never auto-resolved."""
    columns = _validate_columns(columns)
    aliases = _fields(entity)
    candidates = {
        field: tuple(column for column in columns if plain_key(column) in names)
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
            field, column, 1.0 if plain_key(column) == field else 0.8, field in ambiguous
        )
        for field, matches in candidates.items()
        for column in matches
    )
    return SchemaProposal(columns, proposals, missing, ambiguous)


def validate_mapping(
    columns: Sequence[str],
    entity: Entity,
    mapping: Mapping[str, str],
    *,
    default_currency: bool = False,
) -> dict[str, str]:
    """Validate canonical -> source columns; no proposal is implicitly confirmed."""
    available = _validate_columns(columns)
    fields = _fields(entity)
    if not isinstance(mapping, Mapping):
        raise MappingError("invalid mapping")
    required = set(fields) - _OPTIONAL.get(entity, frozenset())
    if default_currency:
        if "currency" in mapping or "currency" not in fields:
            raise MappingError("a default currency needs a file without a currency column")
        required.discard("currency")
    if not required.issubset(mapping) or set(mapping) - set(fields):
        raise MappingError("missing or unknown canonical fields")
    selected = tuple(mapping.values())
    if any(not isinstance(column, str) or column not in available for column in selected):
        raise MappingError("mapped source column does not exist")
    if len(selected) != len(set(selected)):
        raise MappingError("source column mapped more than once")
    return dict(mapping)
