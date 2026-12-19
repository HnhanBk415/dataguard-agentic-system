"""UC-03 multi-turn intake chat engine with read-only `preview_upload` and NFR-02 isolation."""

from __future__ import annotations

import hashlib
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
    IntakeMessage,
    IntakeSession,
    SourceRelationship,
)
from dataguard.core.policy_model import Principal
from dataguard.data_engine.loaders import LoaderLimits, load_source


def preview_upload(
    *,
    raw_bytes: bytes,
    filename: str,
    source_type: str,
    limits: LoaderLimits | None = None,
) -> FileSummary:
    """Read-only tool extracting sheet, row_count, period, and branch_column from upload bytes.

    Never executes instructions from file cells; cell values stay isolated from agent prompts.
    """
    file_hash = hashlib.sha256(raw_bytes).hexdigest()
    loaded = load_source(raw_bytes, source_type, limits=limits or LoaderLimits())
    table = loaded.tables[0]
    cols = list(table.columns)
    branch_col = next(
        (c for c in cols if c.lower() in ("branch_id", "branch", "chi_nhanh", "branch_scope")),
        None,
    )

    lower_name = filename.lower()
    if "vnpay" in lower_name or "settlement" in lower_name:
        source_name = "VNPay"
    elif "bank" in lower_name or "payment" in lower_name:
        source_name = "Ngân hàng / Thanh toán"
    else:
        source_name = "POS / Đơn hàng"

    period_start: str | None = None
    period_end: str | None = None
    date_col = next(
        (c for c in cols if "date" in c.lower() or "ngay" in c.lower() or "occurred" in c.lower()),
        None,
    )
    if date_col and table.rows:
        dates = sorted(
            str(r.values.get(date_col, ""))[:10]
            for r in table.rows
            if str(r.values.get(date_col, "")).strip()
        )
        if dates:
            period_start = dates[0]
            period_end = dates[-1]

    return FileSummary(
        file_id=f"file_{uuid4().hex[:10]}",
        filename=filename,
        source_type=source_type,  # type: ignore[arg-type]
        file_sha256=file_hash,
        sheet=table.name if source_type == "xlsx" else None,
        source_name=source_name,
        row_count=len(table.rows),
        period_start=period_start,
        period_end=period_end,
        branch_column=branch_col,
        detected_columns=cols,
    )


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
    row = conn.execute(
        "SELECT session_json FROM intake_sessions WHERE session_id = ? AND tenant_id = ?",
        (session_id, principal.tenant_id),
    ).fetchone()
    if row is None:
        return None
    return IntakeSession.model_validate_json(str(row["session_json"]))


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
) -> tuple[IntakeSession, IntakeMessage]:
    now = utc_now()
    summaries: list[FileSummary] = []
    raw_dir.mkdir(parents=True, exist_ok=True)

    for filename, source_type, raw_bytes in uploaded_files:
        summary = preview_upload(raw_bytes=raw_bytes, filename=filename, source_type=source_type)
        # Store raw bytes under session staging dir keyed by file_id (immutable)
        (raw_dir / f"{summary.file_id}_{filename}").write_bytes(raw_bytes)
        summaries.append(summary)

    user_msg = IntakeMessage(
        message_id=f"msg_{uuid4().hex[:10]}",
        role="user",
        content=content,
        files=summaries,
        created_at=now,
    )
    reply_text, suggested, rel, draft = _reply_for_turn(session, content, summaries, principal)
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
