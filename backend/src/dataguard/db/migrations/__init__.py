"""Idempotent SQLite migration runner for domain/ (BE1) and workflow/ (BE2) SQL files."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

from dataguard.core.base import utc_now

MIGRATIONS_ROOT = Path(__file__).resolve().parent


def _ensure_migrations_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            group_name TEXT NOT NULL,
            filename TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            applied_at TEXT NOT NULL,
            PRIMARY KEY (group_name, filename)
        )
        """
    )


def apply_migrations(
    conn: sqlite3.Connection,
    groups: tuple[str, ...] = ("domain", "workflow"),
) -> list[str]:
    """Apply pending SQL migrations in deterministic filename order."""
    _ensure_migrations_table(conn)
    applied_now: list[str] = []

    for group in groups:
        group_dir = MIGRATIONS_ROOT / group
        if not group_dir.exists():
            continue
        sql_files = sorted(group_dir.glob("*.sql"))
        for sql_file in sql_files:
            sql_text = sql_file.read_text(encoding="utf-8")
            checksum = hashlib.sha256(sql_text.encode("utf-8")).hexdigest()
            existing = conn.execute(
                "SELECT sha256 FROM schema_migrations WHERE group_name = ? AND filename = ?",
                (group, sql_file.name),
            ).fetchone()
            if existing is not None:
                if existing["sha256"] != checksum:
                    raise RuntimeError(
                        f"Migration checksum mismatch for {group}/{sql_file.name}"
                    )
                continue

            conn.executescript(sql_text)
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute(
                """
                INSERT INTO schema_migrations (group_name, filename, sha256, applied_at)
                VALUES (?, ?, ?, ?)
                """,
                (group, sql_file.name, checksum, utc_now().isoformat()),
            )
            conn.commit()
            applied_now.append(f"{group}/{sql_file.name}")

    return applied_now


def list_applied_migrations(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """Return applied migrations metadata (empty list if table does not exist yet)."""
    table_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if table_exists is None:
        return []
    rows = conn.execute(
        "SELECT group_name, filename, sha256, applied_at "
        "FROM schema_migrations ORDER BY group_name, filename"
    ).fetchall()
    return [dict(row) for row in rows]
