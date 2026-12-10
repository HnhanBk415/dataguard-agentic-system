"""Evidence and provenance produced by reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from .policy_model import Capability


class Provenance(BaseModel):
    source: str  # e.g. "csv:payments.csv", "sqlite:orders"
    locator: str  # row id, sheet!cell, primary key...
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Evidence(BaseModel):
    evidence_id: str
    claim: str  # e.g. "payment P123 amount differs from order O45"
    data: dict[str, Any] = Field(default_factory=dict)
    provenance: list[Provenance]
    capability: Capability = Field(default_factory=Capability)
