"""Consistent isolated SQLite sandbox snapshots via read-only SQLite Backup API (BE3)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import TracebackType
from typing import Any

from dataguard.db.connection import create_readonly_snapshot, get_db_identity


class SandboxSnapshot:
    """Pinned read-only baseline snapshot that clones into isolated in-memory connections.

    - Reads the operational SQLite DB strictly with `mode=ro` + SQLite Backup API.
    - Enables `PRAGMA foreign_keys = ON` on every clone.
    - Supports repeated isolated clones from the same pinned baseline (for EPCR attempts).
    - Guarantees operational DB file bytes and hash remain strictly unchanged.
    """

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = Path(db_path)
        self._pinned_conn: sqlite3.Connection = create_readonly_snapshot(self._db_path)
        identity = get_db_identity(self._pinned_conn)
        self._db_id: str = str(identity.get("db_id", "uninitialized"))
        self._data_version: int = int(identity.get("data_version", 0))
        self._schema_version: str = str(identity.get("schema_version", "none"))
        self._snapshot_id: str = f"snap-{self._db_id}-v{self._data_version}-{self._schema_version}"
        self._clones: list[sqlite3.Connection] = []
        self._closed: bool = False

    @property
    def db_id(self) -> str:
        return self._db_id

    @property
    def data_version(self) -> int:
        return self._data_version

    @property
    def schema_version(self) -> str:
        return self._schema_version

    @property
    def snapshot_id(self) -> str:
        return self._snapshot_id

    @property
    def identity(self) -> dict[str, Any]:
        return {
            "db_id": self._db_id,
            "data_version": self._data_version,
            "schema_version": self._schema_version,
            "snapshot_id": self._snapshot_id,
        }

    def clone(self) -> sqlite3.Connection:
        """Create a fresh isolated in-memory SQLite clone from the pinned baseline."""
        if self._closed:
            raise RuntimeError("Cannot clone a closed SandboxSnapshot.")
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        try:
            self._pinned_conn.backup(conn)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            self._clones.append(conn)
            return conn
        except Exception:
            conn.close()
            raise

    def close(self) -> None:
        """Close and discard all candidate clones and the pinned baseline connection."""
        if self._closed:
            return
        for conn in self._clones:
            try:
                conn.close()
            except Exception:
                pass
        self._clones.clear()
        try:
            self._pinned_conn.close()
        finally:
            self._closed = True

    def __enter__(self) -> SandboxSnapshot:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        _ = (exc_type, exc_val, exc_tb)
        self.close()


__all__ = ["SandboxSnapshot"]
