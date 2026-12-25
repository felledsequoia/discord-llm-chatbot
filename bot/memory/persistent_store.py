"""SQLite storage for curated long-term memory: the only place where saved memories live."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = 1
_ACTIVE = "deleted_at IS NULL AND (expires_at IS NULL OR expires_at > ?)"
_NEWEST_FIRST = "ORDER BY julianday(updated_at) DESC, rowid DESC"  # datetime() would drop the part of a second


@dataclass(slots=True)
class MemoryRecord:
    memory_id: str
    user_id: str
    guild_id: str | None
    channel_id: str | None
    thread_id: str | None
    source_message_id: str | None
    context_type: str
    text: str
    summary: str
    importance: float
    confidence: float
    created_at: str
    updated_at: str
    last_accessed_at: str | None
    expires_at: str | None
    source: str
    deleted_at: str | None
    chroma_id: str | None  # unused since memories left ChromaDB; the column stays so old files open unchanged
    metadata_json: str

    @classmethod
    def from_row(cls, row: sqlite3.Row | dict[str, Any]) -> MemoryRecord:
        payload = dict(row)
        return cls(**payload)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_COLUMNS = [f.name for f in fields(MemoryRecord)]
_SAVE = f"INSERT OR REPLACE INTO curated_memories ({', '.join(_COLUMNS)}) VALUES ({', '.join(':' + c for c in _COLUMNS)})"  # nosec B608 - fixed column names


class PersistentMemoryStore:
    """Curated memories in one SQLite file."""

    def __init__(self, sqlite_path: str | Path) -> None:
        self.sqlite_path = Path(sqlite_path)
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialized = False

    @property
    def initialized(self) -> bool:
        return self._initialized

    async def initialize(self) -> None:
        if self._initialized:
            return
        await asyncio.to_thread(self._bootstrap_sync)
        self._initialized = True

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        """One connection, used by one thread at a time; changes are kept unless an error comes out of the block."""
        with self._lock:
            conn = sqlite3.connect(self.sqlite_path, timeout=30, check_same_thread=False)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA secure_delete=ON")  # removed text is overwritten, not only unlinked [SFT]
                with conn:
                    yield conn
            finally:
                conn.close()

    def _bootstrap_sync(self) -> None:
        with self._open() as conn:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
            if version < 1:
                self._create_schema(conn)
                conn.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
                logger.info("Initialized curated memory schema", extra={"subsys": "memory", "event": "memory_schema_bootstrap"})
            elif version > _SCHEMA_VERSION:
                logger.warning(
                    "Curated memory schema is newer than this code understands",
                    extra={"subsys": "memory", "event": "memory_schema_version_ahead", "detail": {"version": version}},
                )

    def _create_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS curated_memories (
                memory_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                guild_id TEXT,
                channel_id TEXT,
                thread_id TEXT,
                source_message_id TEXT,
                context_type TEXT NOT NULL,
                text TEXT NOT NULL,
                summary TEXT NOT NULL,
                importance REAL NOT NULL DEFAULT 0.5,
                confidence REAL NOT NULL DEFAULT 0.5,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_accessed_at TEXT,
                expires_at TEXT,
                source TEXT NOT NULL,
                deleted_at TEXT,
                chroma_id TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE INDEX IF NOT EXISTS idx_curated_memories_user_active
                ON curated_memories(user_id, deleted_at, expires_at, updated_at);
            CREATE INDEX IF NOT EXISTS idx_curated_memories_guild_active
                ON curated_memories(guild_id, channel_id, thread_id, deleted_at, expires_at);
            CREATE INDEX IF NOT EXISTS idx_curated_memories_context_type
                ON curated_memories(context_type, deleted_at, expires_at);
            CREATE INDEX IF NOT EXISTS idx_curated_memories_last_accessed
                ON curated_memories(last_accessed_at);
            """,
        )

    # --- reading ----------------------------------------------------------------------------------

    async def _read(self, sql: str, params: list[Any]) -> list[MemoryRecord]:
        def run() -> list[MemoryRecord]:
            with self._open() as conn:
                return [MemoryRecord.from_row(row) for row in conn.execute(sql, params)]

        await self.initialize()
        return await asyncio.to_thread(run)

    async def get_memory(self, memory_id: str) -> MemoryRecord | None:
        """One row by its full id, hidden or not."""
        rows = await self._read("SELECT * FROM curated_memories WHERE memory_id = ?", [memory_id])
        return rows[0] if rows else None

    async def count_active(self) -> int:
        """How many memories are neither deleted nor expired."""

        def run() -> int:
            with self._open() as conn:
                return int(conn.execute(f"SELECT count(*) FROM curated_memories WHERE {_ACTIVE}", [_now()]).fetchone()[0])  # nosec B608 - fixed text

        await self.initialize()
        return await asyncio.to_thread(run)

    async def list_memories(self, *, user_id: str | None = None, guild_id: str | None = None, limit: int = 20) -> list[MemoryRecord]:
        """Active memories, newest first."""
        clauses, params = [_ACTIVE], [_now()]
        for column, value in (("user_id", user_id), ("guild_id", guild_id)):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(str(value))
        sql = f"SELECT * FROM curated_memories WHERE {' AND '.join(clauses)} {_NEWEST_FIRST} LIMIT ?"  # nosec B608 - fixed text
        return await self._read(sql, [*params, int(limit)])

    async def find_by_normalized_text(self, *, user_id: str, guild_id: str | None, normalized_text: str) -> MemoryRecord | None:
        """The newest active memory of this person (in this server, if given) whose summary contains the text."""
        clauses, params = [_ACTIVE, "user_id = ?", "instr(lower(summary), lower(?)) > 0"], [_now(), str(user_id), normalized_text]
        if guild_id is not None:
            clauses.append("guild_id = ?")
            params.append(str(guild_id))
        rows = await self._read(f"SELECT * FROM curated_memories WHERE {' AND '.join(clauses)} {_NEWEST_FIRST} LIMIT 1", params)  # nosec B608 - fixed text
        return rows[0] if rows else None

    # --- writing ----------------------------------------------------------------------------------

    async def _write(self, *statements: tuple[str, Any]) -> int:
        """Run the statements as one change; returns how many rows the last one touched."""

        def run() -> int:
            count = 0
            with self._open() as conn:
                for sql, params in statements:
                    count = conn.execute(sql, params).rowcount
            return count

        await self.initialize()
        return await asyncio.to_thread(run)

    async def upsert_memory(self, record: MemoryRecord) -> MemoryRecord:
        await self._write((_SAVE, record.to_dict()))
        return record

    async def quarantine_memory(self, memory_id: str) -> bool:
        """Hide a memory for an operator to review. The row stays, so clearing ``deleted_at`` brings it back."""
        now = _now()
        return await self._write(("UPDATE curated_memories SET deleted_at = ?, updated_at = ? WHERE memory_id = ? AND deleted_at IS NULL", (now, now, memory_id))) > 0

    async def delete_memory(self, memory_id: str) -> bool:
        """Erase a memory for good: the bot tells people it is deleted. [SFT]"""
        return await self._write(("DELETE FROM curated_memories WHERE memory_id = ?", (memory_id,))) > 0

    async def wipe_user_memories(self, user_id: str) -> int:
        """Erase everything about a person, hidden and expired rows too. Returns how many they could still see. [SFT]"""
        who = str(user_id)
        return await self._write(
            (f"DELETE FROM curated_memories WHERE user_id = ? AND NOT ({_ACTIVE})", (who, _now())),  # nosec B608 - fixed text
            ("DELETE FROM curated_memories WHERE user_id = ?", (who,)),
        )


def _now() -> str:
    return datetime.now(UTC).isoformat()
