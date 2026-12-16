"""Deterministic import identity and provider transaction identity."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata


def _identifier(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("identifier must be text")
    result = unicodedata.normalize("NFC", value).strip()
    if not result or any(unicodedata.category(char).startswith("C") for char in result):
        raise ValueError("invalid identifier")
    return result


def import_fingerprint(tenant_id: str, file_sha256: str, filename: str) -> str:
    """Match the current imports uniqueness key: tenant, original hash, filename."""
    if not re.fullmatch(r"[0-9a-f]{64}", file_sha256):
        raise ValueError("invalid SHA-256")
    if not tenant_id or not filename:
        raise ValueError("tenant and filename are required")
    payload = json.dumps(
        [tenant_id, file_sha256, filename], ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def payment_identity(
    tenant_id: str, provider_id: str, provider_txn_id: str
) -> tuple[str, str, str]:
    return _identifier(tenant_id), _identifier(provider_id), _identifier(provider_txn_id)
