"""What the dashboard's SQLite stores share."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from pathlib import Path


class SqliteStore:
    """Thread-safe store: a connection per call, and one more held open in between. [PA]

    When the last connection closes, SQLite copies its log into the file and waits for the
    disk. On the NAS a write takes 45 ms that way, and 0.5 ms with one held open.
    """

    _SCHEMA_VERSION = 1

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        self._initialized = False
        self._keeper: sqlite3.Connection | None = None

    async def initialize(self) -> None:
        if self._initialized:
            return
        await asyncio.to_thread(self._bootstrap_sync)
        self._initialized = True

    def _bootstrap_sync(self) -> None:
        with self._lock:
            if self._keeper is None:
                Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
                self._keeper = self._connect()
            conn = self._keeper
            if int(conn.execute("PRAGMA user_version").fetchone()[0] or 0) < 1:
                self._create_schema_v1(conn)
            conn.execute(f"PRAGMA user_version={self._SCHEMA_VERSION}")
            conn.commit()

    def _create_schema_v1(self, conn: sqlite3.Connection) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        """Let go of the held connection. The next call opens it again."""
        await asyncio.to_thread(self._close_sync)

    def _close_sync(self) -> None:
        with self._lock:
            keeper, self._keeper = self._keeper, None
            self._initialized = False
            if keeper is not None:
                keeper.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.row_factory = sqlite3.Row
        return conn
