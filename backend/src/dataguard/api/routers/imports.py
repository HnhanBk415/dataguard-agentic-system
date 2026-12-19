"""Imports, schema preview, and mapping confirmation endpoints (Owner: BE1, Sprint 1 BE-01B)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import PurePath
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status

from dataguard.api.deps import get_settings, require_principal, require_roles
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.api.schemas import (
    ConfirmMappingRequest,
    ConfirmMappingResponse,
    ImportListItem,
    ImportListResponse,
    ImportMetadataResponse,
    ImportSchemaPreviewResponse,
    ImportUploadResponse,
    RejectMappingRequest,
    RejectMappingResponse,
)
from dataguard.core.base import utc_now
from dataguard.core.policy_model import Principal, Role
from dataguard.core.settings import AppSettings
from dataguard.data_engine.import_service import ImportConflict, materialize_import, register_import
from dataguard.data_engine.intake import (
    IntakeError,
    list_scoped_imports,
    raw_store_dir,
    read_raw,
    resolve_branches,
    retain_raw,
    schema_preview,
    scoped_import,
    select_table,
)
from dataguard.data_engine.loaders import LoaderLimits, SourceLoadError, load_source
from dataguard.data_engine.mapping import MappingError
from dataguard.data_engine.mapping_store import read_mapping
from dataguard.data_engine.normalize import NormalizationError
from dataguard.db.connection import get_connection

router = APIRouter(prefix="/imports", tags=["imports"])
SourceTypeField = Literal["csv", "xlsx", "sqlite"]
EntityField = Literal["orders", "payments", "settlement_records"]


def _db(settings: AppSettings = Depends(get_settings)) -> Iterator[sqlite3.Connection]:
    if not settings.resolved_db_path.exists():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Database is not initialized.")
    conn = get_connection(settings.resolved_db_path)
    try:
        yield conn
    finally:
        conn.close()


def _fail(code: int, exc: Exception, fallback: str) -> HTTPException:
    """Messages from loaders/intake never contain cell values; others get a fixed text."""
    if isinstance(exc, (SourceLoadError, IntakeError, NormalizationError)):
        return HTTPException(code, str(exc))
    return HTTPException(code, fallback)


def _filename(raw: str | None) -> str:
    name = PurePath((raw or "").replace("\\", "/")).name.strip()
    if not name or len(name) > 255 or any(ord(c) < 32 for c in name):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid file name.")
    return name


def _visible(conn: sqlite3.Connection, principal: Principal, import_id: str) -> sqlite3.Row:
    row = scoped_import(conn, principal, import_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Import not found.")
    return row


@router.get(
    "",
    response_model=ImportListResponse,
    responses={code: value for code, value in STANDARD_ERROR_RESPONSES.items() if code != 501},
    summary="List imports whose entire source scope is visible to the caller",
)
def list_imports(
    mapping_status: Literal["pending", "confirmed", "rejected"] | None = Query(
        default=None, alias="status"
    ),
    cursor: str | None = Query(default=None, min_length=1, max_length=128),
    limit: int = Query(default=50, ge=1, le=100),
    principal: Principal = Depends(require_principal),
    conn: sqlite3.Connection = Depends(_db),
) -> ImportListResponse:
    rows = list_scoped_imports(
        conn, principal, mapping_status=mapping_status, cursor=cursor, limit=limit + 1
    )
    return ImportListResponse(
        items=[ImportListItem.model_validate(dict(row)) for row in rows[:limit]],
        next_cursor=rows[limit - 1]["import_id"] if len(rows) > limit else None,
    )


@router.post(
    "",
    response_model=ImportUploadResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Upload raw CSV/XLSX/SQLite source file (read-only raw storage)",
)
def upload_import(
    file: UploadFile = File(...),
    source_type: SourceTypeField = Form(...),
    table_name: str | None = Form(None),
    header_row: int | None = Form(None, ge=1, le=1000),
    principal: Principal = Depends(require_roles(Role.ADMIN, Role.REQUESTER)),
    settings: AppSettings = Depends(get_settings),
    conn: sqlite3.Connection = Depends(_db),
) -> ImportUploadResponse:
    filename = _filename(file.filename)
    limit = LoaderLimits().max_bytes
    data = file.file.read(limit + 1)
    try:
        source = load_source(data, source_type, header_row=header_row, table_name=table_name)
        table = select_table(source, table_name)
        branches = resolve_branches(conn, principal, table)
        retain_raw(raw_store_dir(settings.resolved_db_path), source.sha256, data)
        registration = register_import(
            conn,
            principal,
            filename,
            data,
            source_type,
            verified_branches=branches,
            table_name=table.name,
            header_row=table.header_row,
        )
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Source is outside your scope.") from exc
    except ImportConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (SourceLoadError, IntakeError, MappingError) as exc:
        raise _fail(422, exc, "Source schema is invalid.") from exc
    row = _visible(conn, principal, registration.import_id)
    return ImportUploadResponse(
        import_id=row["import_id"],
        filename=row["filename"],
        source_type=row["source_type"],
        file_sha256=row["file_sha256"],
        row_count=row["row_count"],
        mapping_status=row["mapping_status"],
        warnings=list(source.warnings),
    )


@router.get(
    "/{import_id}",
    response_model=ImportMetadataResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Fetch scoped import metadata and SHA-256 fingerprint",
)
def get_import(
    import_id: str,
    principal: Principal = Depends(require_principal),
    conn: sqlite3.Connection = Depends(_db),
) -> ImportMetadataResponse:
    row = _visible(conn, principal, import_id)
    fields = ImportMetadataResponse.model_fields
    return ImportMetadataResponse.model_validate({k: row[k] for k in fields})


@router.get(
    "/{import_id}/schema",
    response_model=ImportSchemaPreviewResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Preview detected source schema and mapping proposal",
)
def get_import_schema(
    import_id: str,
    entity: EntityField | None = Query(None),
    principal: Principal = Depends(require_principal),
    settings: AppSettings = Depends(get_settings),
    conn: sqlite3.Connection = Depends(_db),
) -> ImportSchemaPreviewResponse:
    row = _visible(conn, principal, import_id)
    try:
        return schema_preview(row, raw_store_dir(settings.resolved_db_path), entity)
    except (SourceLoadError, IntakeError) as exc:
        raise _fail(409, exc, "Stored source is unavailable.") from exc


@router.put(
    "/{import_id}/mapping",
    response_model=ConfirmMappingResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Confirm versioned column mapping (authorized admin only)",
)
def confirm_import_mapping(
    import_id: str,
    payload: ConfirmMappingRequest,
    principal: Principal = Depends(require_roles(Role.ADMIN)),
    settings: AppSettings = Depends(get_settings),
    conn: sqlite3.Connection = Depends(_db),
) -> ConfirmMappingResponse:
    """Confirm, then materialize the retained bytes; both steps are idempotent on retry."""
    row = _visible(conn, principal, import_id)
    data = read_raw(raw_store_dir(settings.resolved_db_path), row["file_sha256"])
    try:
        if data is None:
            # Only seeded imports already have records without a retained upload.
            if not conn.execute(
                "SELECT 1 FROM source_records WHERE import_id=? AND tenant_id=?",
                (import_id, principal.tenant_id),
            ).fetchone():
                raise ImportConflict("Stored source unavailable.")
            if read_mapping(conn, import_id, principal).mapping != payload:
                raise ImportConflict("Seeded source cannot be remapped.")
            saved = read_mapping(conn, import_id, principal)
        else:
            materialize_import(
                conn, principal, import_id, data, row["source_type"], confirmation=payload
            )
            saved = read_mapping(conn, import_id, principal)
    except PermissionError as exc:
        raise HTTPException(404, "Import not found.") from exc
    except NormalizationError as exc:
        raise _fail(422, exc, "Rows do not fit the mapping.") from exc
    except ImportConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except MappingError as exc:
        if "stale" in str(exc):
            raise HTTPException(409, "Source version is stale.") from exc
        raise HTTPException(422, "Mapping is invalid.") from exc
    return ConfirmMappingResponse(
        import_id=import_id,
        mapping_version=saved.mapping_version,
        mapping_status="confirmed",
        confirmed_by=saved.confirmed_by,
        confirmed_at=saved.confirmed_at,
    )


@router.post(
    "/{import_id}/mapping/reject",
    response_model=RejectMappingResponse,
    responses={code: value for code, value in STANDARD_ERROR_RESPONSES.items() if code != 501},
    summary="Reject an import column mapping with mandatory reason (admin only)",
)
def reject_import_mapping(
    import_id: str,
    payload: RejectMappingRequest,
    principal: Principal = Depends(require_roles(Role.ADMIN)),
    conn: sqlite3.Connection = Depends(_db),
) -> RejectMappingResponse:
    _visible(conn, principal, import_id)
    now = utc_now()
    with conn:
        conn.execute(
            "UPDATE imports SET mapping_status = 'rejected' WHERE import_id = ?",
            (import_id,),
        )
    return RejectMappingResponse(
        import_id=import_id,
        mapping_status="rejected",
        reason=payload.reason.strip(),
        rejected_by=principal.user_id,
        rejected_at=now,
    )
