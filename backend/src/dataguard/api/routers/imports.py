"""Imports, schema preview, and mapping confirmation endpoints (Owner: BE1, Sprint 1 BE-01B)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, File, Form, UploadFile

from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import (
    ConfirmMappingRequest,
    ConfirmMappingResponse,
    ImportMetadataResponse,
    ImportSchemaPreviewResponse,
    ImportUploadResponse,
)
from dataguard.core.base import ServiceNotReadyError

router = APIRouter(prefix="/imports", tags=["imports"])


@router.post(
    "",
    response_model=ImportUploadResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Upload raw CSV/XLSX/SQLite source file (read-only raw storage)",
)
def upload_import(
    file: UploadFile = File(...),
    source_type: Literal["csv", "xlsx", "sqlite"] = Form(...),
) -> ImportUploadResponse:
    _ = (file, source_type)
    raise ServiceNotReadyError("POST /api/v1/imports", owner="BE1", planned_sprint="S1 BE-01B")


@router.get(
    "/{import_id}",
    response_model=ImportMetadataResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Fetch scoped import metadata and SHA-256 fingerprint",
)
def get_import(import_id: str) -> ImportMetadataResponse:
    _ = import_id
    raise ServiceNotReadyError(
        "GET /api/v1/imports/{import_id}", owner="BE1", planned_sprint="S1 BE-01B"
    )


@router.get(
    "/{import_id}/schema",
    response_model=ImportSchemaPreviewResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Preview detected source schema and mapping proposal",
)
def get_import_schema(import_id: str) -> ImportSchemaPreviewResponse:
    _ = import_id
    raise ServiceNotReadyError(
        "GET /api/v1/imports/{import_id}/schema", owner="BE1", planned_sprint="S1 BE-01B"
    )


@router.put(
    "/{import_id}/mapping",
    response_model=ConfirmMappingResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Confirm versioned column mapping (authorized admin only)",
)
def confirm_import_mapping(
    import_id: str,
    _payload: ConfirmMappingRequest,
) -> ConfirmMappingResponse:
    _ = import_id
    raise ServiceNotReadyError(
        "PUT /api/v1/imports/{import_id}/mapping", owner="BE1", planned_sprint="S1 BE-01B"
    )
