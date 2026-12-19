"""UC-03 multi-turn intake chat endpoints (/api/v1/intake/sessions/*)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import StreamingResponse

from dataguard.api.deps import get_settings, require_principal
from dataguard.api.errors import STANDARD_ERROR_RESPONSES
from dataguard.core.intake import IntakeFileUpdate, IntakeSession, IntakeSessionListResponse
from dataguard.core.policy_model import Principal
from dataguard.core.settings import AppSettings
from dataguard.data_engine.import_service import ImportConflict, register_import
from dataguard.data_engine.intake import (
    IntakeError,
    raw_store_dir,
    resolve_branches,
    retain_raw,
    select_table,
)
from dataguard.data_engine.loaders import SourceLoadError, load_source
from dataguard.data_engine.mapping import MappingError
from dataguard.db.connection import get_connection
from dataguard.intake.chat import (
    append_chat_turn,
    create_intake_session,
    get_scoped_intake_session,
    list_intake_sessions,
    reselect_table,
    save_intake_session,
    staged_path,
)

router = APIRouter(prefix="/intake/sessions", tags=["intake-chat"])


def _db(settings: AppSettings = Depends(get_settings)) -> Iterator[sqlite3.Connection]:
    if not settings.resolved_db_path.exists():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Database is not initialized.")
    conn = get_connection(settings.resolved_db_path)
    try:
        yield conn
    finally:
        conn.close()


def _infer_source_type(filename: str) -> Literal["csv", "xlsx", "sqlite"]:
    lower = filename.lower()
    if lower.endswith(".xlsx"):
        return "xlsx"
    if lower.endswith((".sqlite", ".sqlite3", ".db")):
        return "sqlite"
    return "csv"


def _source_error(exc: Exception) -> HTTPException:
    """Loader and intake messages never contain cell values; other errors get a fixed text."""
    if isinstance(exc, PermissionError):
        return HTTPException(403, "Source is outside your scope.")
    if isinstance(exc, ImportConflict):
        return HTTPException(409, str(exc))
    if isinstance(exc, (SourceLoadError, IntakeError)):
        return HTTPException(422, str(exc))
    return HTTPException(422, "Source schema is invalid.")


_SOURCE_ERRORS = (PermissionError, ImportConflict, SourceLoadError, IntakeError, MappingError)


@router.post(
    "",
    response_model=IntakeSession,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Create a new multi-turn UC-03 intake chat session",
)
def start_intake_session(
    principal: Principal = Depends(require_principal),
    conn: sqlite3.Connection = Depends(_db),
) -> IntakeSession:
    return create_intake_session(conn, principal)


@router.get(
    "",
    response_model=IntakeSessionListResponse,
    responses=STANDARD_ERROR_RESPONSES,
    summary="List the caller's own saved intake conversations, newest first",
)
def list_sessions(
    limit: int = Query(default=20, ge=1, le=100),
    principal: Principal = Depends(require_principal),
    conn: sqlite3.Connection = Depends(_db),
) -> IntakeSessionListResponse:
    return IntakeSessionListResponse(items=list_intake_sessions(conn, principal, limit=limit))


@router.get(
    "/{session_id}",
    response_model=IntakeSession,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Fetch full intake chat history, file summaries, source relationship, and draft",
)
def get_intake_session(
    session_id: str,
    principal: Principal = Depends(require_principal),
    conn: sqlite3.Connection = Depends(_db),
) -> IntakeSession:
    session = get_scoped_intake_session(conn, principal, session_id)
    if session is None:
        raise HTTPException(404, "Intake session not found.")
    return session


@router.post(
    "/{session_id}/messages",
    responses=STANDARD_ERROR_RESPONSES,
    summary="Send a chat message with optional multiple files (JSON default or ?stream=true SSE)",
)
async def post_intake_message(
    session_id: str,
    content: str = Form(default=""),
    client_message_id: str | None = Form(default=None, max_length=128),
    files: list[UploadFile] = File(default=[]),
    stream: bool = Query(default=False),
    principal: Principal = Depends(require_principal),
    conn: sqlite3.Connection = Depends(_db),
    settings: AppSettings = Depends(get_settings),
):
    session = get_scoped_intake_session(conn, principal, session_id)
    if session is None:
        raise HTTPException(404, "Intake session not found.")

    uploaded: list[tuple[str, str, bytes]] = []
    for f in files:
        fname = Path(f.filename or "upload.csv").name
        stype = _infer_source_type(fname)
        raw = await f.read()
        uploaded.append((fname, stype, raw))

    staging_dir = raw_store_dir(settings.resolved_db_path) / "intake_staging" / session_id
    try:
        updated, assistant_msg = append_chat_turn(
            conn,
            session,
            principal,
            content=content,
            uploaded_files=uploaded,
            raw_dir=staging_dir,
            client_message_id=client_message_id,
        )
    except _SOURCE_ERRORS as exc:
        raise _source_error(exc) from exc

    if stream:
        def _sse():
            for word in assistant_msg.content.split(" "):
                yield f"data: {json.dumps({'delta': word + ' '}, ensure_ascii=False)}\n\n"
            done_payload = json.dumps(
                {
                    "session": updated.model_dump(mode="json"),
                    "message": assistant_msg.model_dump(mode="json"),
                },
                ensure_ascii=False,
            )
            yield f"event: done\ndata: {done_payload}\n\n"

        return StreamingResponse(_sse(), media_type="text/event-stream")

    return {"session": updated, "message": assistant_msg}


@router.patch(
    "/{session_id}/files/{file_id}",
    response_model=IntakeSession,
    responses=STANDARD_ERROR_RESPONSES,
    summary="Choose another sheet or header row for a file that is not submitted yet",
)
def update_intake_file(
    session_id: str,
    file_id: str,
    payload: IntakeFileUpdate,
    principal: Principal = Depends(require_principal),
    conn: sqlite3.Connection = Depends(_db),
    settings: AppSettings = Depends(get_settings),
) -> IntakeSession:
    session = get_scoped_intake_session(conn, principal, session_id)
    if session is None:
        raise HTTPException(404, "Intake session not found.")
    staging_dir = raw_store_dir(settings.resolved_db_path) / "intake_staging" / session_id
    try:
        return reselect_table(conn, session, principal, file_id, payload, raw_dir=staging_dir)
    except LookupError as exc:
        raise HTTPException(404, "File not found.") from exc
    except _SOURCE_ERRORS as exc:
        raise _source_error(exc) from exc


@router.post(
    "/{session_id}/submit",
    responses=STANDARD_ERROR_RESPONSES,
    summary="Commit staged intake files into /imports (409 duplicate, 422 invalid)",
)
def submit_intake_session(
    session_id: str,
    principal: Principal = Depends(require_principal),
    conn: sqlite3.Connection = Depends(_db),
    settings: AppSettings = Depends(get_settings),
) -> dict:
    session = get_scoped_intake_session(conn, principal, session_id)
    if session is None:
        raise HTTPException(404, "Intake session not found.")
    if not session.files:
        raise HTTPException(422, "No files attached in this intake session.")

    staging_dir = raw_store_dir(settings.resolved_db_path) / "intake_staging" / session_id
    raw_store = raw_store_dir(settings.resolved_db_path)
    try:
        # Same gate as POST /imports: the branch scope comes from the file, not from the user.
        checked = []
        for f in session.files:
            path = staged_path(staging_dir, f)
            if not path.is_file():
                raise ImportConflict(f"Staged file {f.filename} is missing; attach it again.")
            raw_bytes = path.read_bytes()
            source = load_source(
                raw_bytes, f.source_type, header_row=f.header_row, table_name=f.sheet
            )
            table = select_table(source, f.sheet)
            checked.append(
                (f, raw_bytes, source, table, resolve_branches(conn, principal, table))
            )
        import_ids: list[str] = []
        for f, raw_bytes, source, table, branches in checked:
            retain_raw(raw_store, source.sha256, raw_bytes)
            registration = register_import(
                conn,
                principal,
                f.filename,
                raw_bytes,
                f.source_type,
                verified_branches=branches,
                table_name=table.name,
                header_row=table.header_row,
            )
            if registration.import_id not in import_ids:
                import_ids.append(registration.import_id)
    except _SOURCE_ERRORS as exc:
        raise _source_error(exc) from exc

    updated = session.model_copy(
        update={
            "data_status": "pending_mapping",
            "import_ids": import_ids,
        }
    )
    save_intake_session(conn, updated)
    return {
        "session_id": session_id,
        "import_ids": import_ids,
        "data_status": updated.data_status,
        "source_relationship": updated.source_relationship.value,
    }
