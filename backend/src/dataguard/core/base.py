"""Base strict models, canonical serialization, and shared version/error primitives."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def canonical_json(value: Any) -> str:
    """Serialize models or JSON-compatible objects into deterministic canonical JSON."""
    if isinstance(value, BaseModel):
        payload = value.model_dump(mode="json")
    else:
        payload = value
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_canonical(value: Any) -> str:
    """Compute a deterministic SHA-256 hex digest over canonical JSON."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class StrictModel(BaseModel):
    """Base contract model enforcing strict schema boundaries (no undeclared fields)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    def canonical_json(self) -> str:
        return canonical_json(self)

    def canonical_hash(self) -> str:
        return sha256_canonical(self)


class VersionStamp(StrictModel):
    """Immutable version vector pinning baseline state across policy, simulation, and commit."""

    data_version: StrictInt = Field(ge=0)
    policy_version: str = Field(min_length=1)
    rule_version: str = Field(min_length=1)
    evidence_version: StrictInt = Field(ge=0)
    contract_version: str = Field(default="contracts-v1", min_length=1)
    schema_version: str = Field(default="domain-0001", min_length=1)


class ServiceNotReadyError(RuntimeError):
    """Raised by placeholder boundaries whose owning engine is scheduled in a later task."""

    def __init__(self, endpoint_or_service: str, owner: str, planned_sprint: str) -> None:
        self.endpoint_or_service = endpoint_or_service
        self.owner = owner
        self.planned_sprint = planned_sprint
        self.code = "NOT_IMPLEMENTED"
        super().__init__(
            f"{endpoint_or_service} is not implemented yet "
            f"(owner: {owner}, planned: {planned_sprint})."
        )
