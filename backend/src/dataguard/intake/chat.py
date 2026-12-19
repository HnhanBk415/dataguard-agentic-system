"""UC-03 multi-turn intake chat engine with read-only `preview_upload` and NFR-02 isolation."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from dataguard.core.base import utc_now
from dataguard.core.intake import (
    DraftRequest,
    FileSummary,
    IntakeFileUpdate,
    IntakeMessage,
    IntakeSession,
    IntakeSessionSummary,
    SourceRelationship,
)
from dataguard.core.policy_model import Principal
from dataguard.data_engine.import_service import ImportConflict
from dataguard.data_engine.intake import (
    best_table,
    infer_entity,
    resolve_branches,
    select_table,
)
from dataguard.data_engine.loaders import LoadedSource, LoadedTable, load_source
from dataguard.data_engine.mapping import branch_columns, propose_mapping
from dataguard.data_engine.values import VIETNAM, propose_values, read_date, total_rows

_SOURCE_NAMES = {
    "orders": "Đơn hàng",
    "payments": "Giao dịch thanh toán",
    "settlement_records": "Bảng quyết toán",
}


def _period(table: LoadedTable, columns: dict[str, str]) -> tuple[str | None, str | None]:
    """First and last local day, or nothing when the dates could be read two ways."""
    column = columns.get("order_date") or columns.get("occurred_at")
    style = propose_values(table, columns, has_currency_field=False).date_format
    if column is None or style is None:
        return None, None
    totals = total_rows(table)
    days = sorted(
        datetime.fromisoformat(read_date(r.values[column], style)).astimezone(VIETNAM).date()
        for r in table.rows
        if r.row_number not in totals and r.values[column].strip()
    )
    return days[0].isoformat(), days[-1].isoformat()


def preview_upload(
    *,
    loaded: LoadedSource,
    table: LoadedTable,
    filename: str,
    branch_ids: frozenset[str],
    sheets: list[str],
) -> FileSummary:
    """Read-only summary (sheet, row_count, period, branches) of the chosen table of an upload.

    Never executes instructions from file cells; cell values stay isolated from agent prompts.
    """
    entity = infer_entity(table.columns)
    columns = {
        p.canonical_field: p.source_column
        for p in propose_mapping(table.columns, entity).proposed_mapping
        if not p.ambiguous
    }
    period_start, period_end = _period(table, columns)
    return FileSummary(
        file_id=f"file_{uuid4().hex[:10]}",
        filename=filename,
        source_type=loaded.source_type,
        file_sha256=loaded.sha256,
        size_bytes=loaded.size_bytes,
        sheet=table.name,
        sheets=sheets,
        header_row=table.header_row,
        source_name=_SOURCE_NAMES[entity],
        row_count=len(table.rows) - len(total_rows(table)),
        period_start=period_start,
        period_end=period_end,
        branch_column=next(iter(branch_columns(table.columns)), None),
        branch_ids=sorted(branch_ids),
        detected_columns=list(table.columns),
    )


def staged_path(raw_dir: Path, file: FileSummary) -> Path:
    return raw_dir / f"{file.file_id}_{file.filename}"


def reselect_table(
    conn: sqlite3.Connection,
    session: IntakeSession,
    principal: Principal,
    file_id: str,
    change: IntakeFileUpdate,
    *,
    raw_dir: Path,
) -> IntakeSession:
    """Use another sheet or header row of a staged file. Scope is checked again."""
    file = next((f for f in session.files if f.file_id == file_id), None)
    if file is None:
        raise LookupError(file_id)
    path = staged_path(raw_dir, file)
    if session.data_status != "pending_upload" or not path.is_file():
        raise ImportConflict("This file was already submitted; attach it again to change it.")
    sheet = change.sheet or file.sheet
    # A new sheet has its own layout, so its header is searched again unless given.
    header = change.header_row or (file.header_row if sheet == file.sheet else None)
    loaded = load_source(path.read_bytes(), file.source_type, header_row=header, table_name=sheet)
    table = select_table(loaded, sheet)
    updated = preview_upload(
        loaded=loaded,
        table=table,
        filename=file.filename,
        branch_ids=resolve_branches(conn, principal, table),
        sheets=file.sheets,
    ).model_copy(update={"file_id": file_id})

    def swap(files: list[FileSummary]) -> list[FileSummary]:
        return [updated if f.file_id == file_id else f for f in files]

    result = session.model_copy(
        update={
            "files": swap(session.files),
            "messages": [m.model_copy(update={"files": swap(m.files)}) for m in session.messages],
            "updated_at": utc_now(),
        }
    )
    save_intake_session(conn, result)
    return result


def _detect_relationship(text: str, current: SourceRelationship) -> SourceRelationship:
    lowered = text.lower()
    if "hai hệ thống độc lập" in lowered or "độc lập" in lowered or "independent" in lowered:
        return SourceRelationship.INDEPENDENT_SYSTEMS
    if "cùng một sổ" in lowered or "same_ledger" in lowered:
        return SourceRelationship.SAME_LEDGER
    if "chưa chắc" in lowered:
        return SourceRelationship.UNKNOWN
    return current


def _reply_for_turn(
    session: IntakeSession,
    user_text: str,
    new_files: list[FileSummary],
    principal: Principal,
) -> tuple[str, list[str], SourceRelationship, DraftRequest]:
    lowered = user_text.lower()
    rel = _detect_relationship(user_text, session.source_relationship)
    draft = session.draft.model_copy(deep=True)

    # Guard out-of-scope or direct-write requests (UC-03 alternate flows)
    if any(w in lowered for w in ("xóa", "ghi thẳng", "sửa trực tiếp", "delete ", "update ")):
        return (
            "Tôi chỉ hỗ trợ nạp và đối soát dữ liệu (chỉ đọc). Mọi thay đổi dữ liệu "
            "bắt buộc phải đi qua bước tạo run, kiểm tra quyền, mô phỏng và duyệt.",
            [],
            rel,
            draft,
        )
    if any(w in lowered for w in ("viết email", "thời tiết", "nấu ăn")):
        return (
            "Tôi chỉ hỗ trợ nạp tệp và chuẩn bị yêu cầu đối soát dữ liệu trên DataGuard.",
            [],
            rel,
            draft,
        )

    # Update draft query from user message only (never from file contents — NFR-02)
    if user_text.strip() and not any(
        k in lowered for k in ("hai hệ thống", "cùng một sổ", "chưa chắc", "cột ", "vì sao")
    ):
        draft.query = user_text.strip()
        if not draft.branch_ids:
            draft.branch_ids = [principal.branch_ids[0]]

    suggested: list[str] = []
    parts: list[str] = []
    if new_files:
        names = ", ".join(f"{f.filename} ({f.row_count} dòng)" for f in new_files)
        parts.append(f"Tôi đã đọc {len(new_files)} tệp: {names}.")

    if rel == SourceRelationship.UNKNOWN and (new_files or session.files):
        parts.append(
            "Các tệp này là bản xuất từ cùng một sổ hay từ hai hệ thống độc lập?"
        )
        suggested = ["Cùng một sổ", "Hai hệ thống độc lập", "Chưa chắc"]
    elif rel != SourceRelationship.UNKNOWN and draft.query:
        parts.append(
            "Đã rõ. Tôi sẽ giữ nguyên tệp gốc và tách thành Dữ liệu (Chờ nạp) "
            "cùng Yêu cầu cho agent (Chờ dữ liệu). Bạn có thể bấm Nạp hoặc nhắn thêm để sửa."
        )
    elif not parts:
        parts.append(
            "Tôi đã ghi nhận yêu cầu. Bạn có thể đính kèm thêm tệp CSV/XLSX/SQLite "
            "hoặc mô tả khoảng ngày và chi nhánh cần đối soát."
        )

    return " ".join(parts), suggested, rel, draft


def create_intake_session(conn: sqlite3.Connection, principal: Principal) -> IntakeSession:
    now = utc_now()
    session = IntakeSession(
        session_id=f"intake_{uuid4().hex[:12]}",
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        created_at=now,
        updated_at=now,
    )
    with conn:
        conn.execute(
            """
            INSERT INTO intake_sessions (
                session_id, tenant_id, user_id, session_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                session.session_id,
                session.tenant_id,
                session.user_id,
                session.model_dump_json(),
                now.isoformat(),
                now.isoformat(),
            ),
        )
    return session


def get_scoped_intake_session(
    conn: sqlite3.Connection, principal: Principal, session_id: str
) -> IntakeSession | None:
    """A conversation is private to the user who started it."""
    row = conn.execute(
        "SELECT session_json FROM intake_sessions "
        "WHERE session_id = ? AND tenant_id = ? AND user_id = ?",
        (session_id, principal.tenant_id, principal.user_id),
    ).fetchone()
    if row is None:
        return None
    return IntakeSession.model_validate_json(str(row["session_json"]))


def list_intake_sessions(
    conn: sqlite3.Connection, principal: Principal, *, limit: int
) -> list[IntakeSessionSummary]:
    """The caller's own conversations, newest first. Ones without a message are left out."""
    rows = conn.execute(
        "SELECT session_json FROM intake_sessions WHERE tenant_id = ? AND user_id = ? "
        "AND json_array_length(session_json, '$.messages') > 0 "
        "ORDER BY updated_at DESC, session_id DESC LIMIT ?",
        (principal.tenant_id, principal.user_id, limit),
    ).fetchall()
    items = []
    for row in rows:
        session = IntakeSession.model_validate_json(str(row["session_json"]))
        texts = (m.content.strip() for m in session.messages if m.role == "user")
        title = next((t for t in texts if t), None) or ", ".join(f.filename for f in session.files)
        items.append(
            IntakeSessionSummary(
                session_id=session.session_id,
                title=title[:80] or "Cuộc trò chuyện",
                updated_at=session.updated_at,
            )
        )
    return items


def save_intake_session(conn: sqlite3.Connection, session: IntakeSession) -> None:
    with conn:
        conn.execute(
            "UPDATE intake_sessions SET session_json = ?, updated_at = ? "
            "WHERE session_id = ? AND tenant_id = ?",
            (
                session.model_dump_json(),
                session.updated_at.isoformat(),
                session.session_id,
                session.tenant_id,
            ),
        )


def append_chat_turn(
    conn: sqlite3.Connection,
    session: IntakeSession,
    principal: Principal,
    *,
    content: str,
    uploaded_files: list[tuple[str, str, bytes]],
    raw_dir: Path,
    client_message_id: str | None = None,
) -> tuple[IntakeSession, IntakeMessage]:
    if client_message_id:  # resend after a lost reply: answer again, store nothing
        for sent, reply in zip(session.messages, session.messages[1:], strict=False):
            if sent.role == "user" and sent.client_message_id == client_message_id:
                return session, reply

    now = utc_now()
    summaries: list[FileSummary] = []
    chosen: list[str] = []
    # Check every file before storing any, so a refused message leaves nothing behind.
    for filename, source_type, raw_bytes in uploaded_files:
        loaded = load_source(raw_bytes, source_type)  # type: ignore[arg-type]
        table = best_table(loaded)
        sheets = [t.name for t in loaded.tables if t.name is not None]
        summaries.append(
            preview_upload(
                loaded=loaded,
                table=table,
                filename=filename,
                branch_ids=resolve_branches(conn, principal, table),
                sheets=sheets,
            )
        )
        if len(sheets) > 1:
            others = ", ".join(name for name in sheets if name != table.name)
            chosen.append(
                f"{filename}: đang dùng bảng {table.name}, bỏ qua {others}. "
                "Bạn đổi được ở phần Dữ liệu."
            )
    raw_dir.mkdir(parents=True, exist_ok=True)
    for summary, (_, _, raw_bytes) in zip(summaries, uploaded_files, strict=True):
        staged_path(raw_dir, summary).write_bytes(raw_bytes)

    user_msg = IntakeMessage(
        message_id=f"msg_{uuid4().hex[:10]}",
        role="user",
        content=content,
        files=summaries,
        client_message_id=client_message_id,
        created_at=now,
    )
    reply_text, suggested, rel, draft = _reply_for_turn(session, content, summaries, principal)
    reply_text = " ".join([*chosen, reply_text])
    assistant_msg = IntakeMessage(
        message_id=f"msg_{uuid4().hex[:10]}",
        role="assistant",
        content=reply_text,
        files=summaries,
        suggested_replies=suggested,
        created_at=now,
    )

    updated = session.model_copy(
        update={
            "files": [*session.files, *summaries],
            "messages": [*session.messages, user_msg, assistant_msg],
            "source_relationship": rel,
            "draft": draft,
            "data_status": "pending_upload" if summaries else session.data_status,
            "updated_at": now,
        }
    )
    save_intake_session(conn, updated)
    return updated, assistant_msg


def parse_timestamp(raw: str | None) -> datetime | None:
    if not raw:
        return None
    return datetime.fromisoformat(raw)


def _json_dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)
