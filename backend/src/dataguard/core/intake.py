"""Contracts for UC-03 multi-turn intake chat, file summaries, and draft requests."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import Field, StrictInt

from .base import StrictModel, utc_now


class SourceRelationship(StrEnum):
    SAME_LEDGER = "same_ledger"
    INDEPENDENT_SYSTEMS = "independent_systems"
    UNKNOWN = "unknown"


class FileSummary(StrictModel):
    """Structured metadata extracted by read-only `preview_upload` tool (never raw cell prompt)."""

    file_id: str = Field(min_length=1)
    filename: str = Field(min_length=1)
    source_type: Literal["csv", "xlsx", "sqlite"]
    file_sha256: str = Field(min_length=1)
    sheet: str | None = None
    sheets: list[str] = Field(default_factory=list)  # every readable sheet or table
    header_row: StrictInt | None = Field(default=None, ge=1)
    source_name: str = ""
    row_count: StrictInt = Field(ge=0)
    size_bytes: StrictInt | None = Field(default=None, ge=0)
    period_start: str | None = None
    period_end: str | None = None
    branch_column: str | None = None
    branch_ids: list[str] = Field(default_factory=list)  # verified server-side, never guessed
    detected_columns: list[str] = Field(default_factory=list)
    import_id: str | None = None


class IntakeFileUpdate(StrictModel):
    """Correct which sheet and row of a staged file are used."""

    sheet: str | None = None
    header_row: StrictInt | None = Field(default=None, ge=1, le=1000)


class DraftRequest(StrictModel):
    """Separated agent task draft produced from user chat messages only (NFR-02)."""

    query: str = ""
    branch_ids: list[str] = Field(default_factory=list)
    date_start: str | None = None
    date_end: str | None = None
    status: Literal["waiting_for_data", "ready_for_run"] = "waiting_for_data"


class IntakeMessage(StrictModel):
    """Single turn in an intake chat session."""

    message_id: str = Field(min_length=1)
    role: Literal["user", "assistant"]
    content: str
    files: list[FileSummary] = Field(default_factory=list)
    suggested_replies: list[str] = Field(default_factory=list)
    client_message_id: str | None = None
    created_at: datetime = Field(default_factory=utc_now)


class IntakeSession(StrictModel):
    """Persistent UC-03 chat session separating untrusted file data from user instructions."""

    session_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    data_status: Literal["pending_upload", "pending_mapping", "confirmed"] = "pending_upload"
    source_relationship: SourceRelationship = SourceRelationship.UNKNOWN
    files: list[FileSummary] = Field(default_factory=list)
    messages: list[IntakeMessage] = Field(default_factory=list)
    draft: DraftRequest = Field(default_factory=DraftRequest)
    import_ids: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class IntakeSessionSummary(StrictModel):
    """One saved conversation in the owner's history."""

    session_id: str = Field(min_length=1)
    title: str
    updated_at: datetime


class IntakeSessionListResponse(StrictModel):
    items: list[IntakeSessionSummary] = Field(default_factory=list)
