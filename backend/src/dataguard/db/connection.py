"""SQLite connection factory, read-only snapshot helper, and DB identity queries."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any


def get_connection(db_path: Path | str, *, read_only: bool = False) -> sqlite3.Connection:
    """Open a SQLite connection with foreign keys enabled and WAL mode for writable DBs."""
    path = Path(db_path)
    if read_only:
        if not path.exists():
            raise FileNotFoundError(f"SQLite database not found: {path}")
        uri = f"file:{path.resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA query_only = ON")
        return conn

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def create_readonly_snapshot(db_path: Path | str) -> sqlite3.Connection:
    """Create an isolated in-memory SQLite clone using the SQLite Backup API."""
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"SQLite database not found for snapshot: {path}")
    sandbox = sqlite3.connect(":memory:", check_same_thread=False)
    try:
        uri = f"file:{path.resolve().as_posix()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as source:
            source.backup(sandbox)
        sandbox.row_factory = sqlite3.Row
        sandbox.execute("PRAGMA foreign_keys = ON")
        return sandbox
    except Exception:
        sandbox.close()
        raise


def get_db_identity(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return stable database identity and current global version from system_state."""
    row = conn.execute(
        "SELECT db_id, data_version, schema_version, updated_at FROM system_state WHERE id = 1"
    ).fetchone()
    if row is None:
        return {"db_id": "uninitialized", "data_version": 0, "schema_version": "none"}
    return dict(row)
