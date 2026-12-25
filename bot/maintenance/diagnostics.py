"""Maintenance diagnostics and SQLite WAL checkpoint utilities."""

from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
from typing import Any

from bot.utils.logging import get_logger

logger = get_logger(__name__)

DISK_WARN_PCT = 90

# ---------------------------------------------------------------------------
# Size helpers
# ---------------------------------------------------------------------------


async def _dir_size(path: str) -> int:
    """Return total size of *path* (dir or file) using os.walk on a thread."""
    path = os.path.expandvars(os.path.expanduser(path))
    if not os.path.exists(path):
        return 0
    try:
        return await asyncio.to_thread(_dir_size_sync, path)
    except (OSError, RuntimeError):
        return 0


def _dir_size_sync(path: str) -> int:
    if os.path.isfile(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for f in filenames:
            fp = os.path.join(dirpath, f)
            try:
                if not os.path.islink(fp):
                    total += os.path.getsize(fp)
            except OSError:
                continue
    return total


def _fmt_bytes(n: int) -> str:
    """Human-readable byte count."""
    if n < 1024:
        return f"{n} B"
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1024.0
        if n < 1024:
            return f"{n:.1f} {unit}"
    return f"{n:.1f} PB"


# ---------------------------------------------------------------------------
# Storage status
# ---------------------------------------------------------------------------


async def get_storage_status(config: dict[str, Any]) -> str:
    """Sizes of what the bot keeps on disk, one per line, and a warning when the disk is nearly full."""
    places = {
        "memory DB": config.get("PERSISTENT_MEMORY_SQLITE_PATH"),
        "server archive DB": config.get("SERVER_ARCHIVE_DB_PATH"),
        "ChromaDB": config.get("PERSISTENT_MEMORY_CHROMA_PATH"),
        "vision data": "vision_data",
        "speech models": os.getenv("STT_CACHE_DIR", "stt/cache"),
        "logs": "logs",
    }
    lines = [f"{name}: {_fmt_bytes(await _dir_size(str(path)))}" for name, path in places.items() if path and os.path.exists(path)]
    disk = await asyncio.to_thread(shutil.disk_usage, ".")
    used_pct = 100 * (disk.total - disk.free) / disk.total
    if used_pct >= DISK_WARN_PCT:
        lines.append(f"⚠️ disk {used_pct:.0f}% full, {_fmt_bytes(disk.free)} left")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# WAL checkpoint
# ---------------------------------------------------------------------------


async def checkpoint_wal(db_path: str) -> bool:
    """Safely checkpoint and truncate the SQLite WAL at *db_path*.

    Returns ``True`` on success, ``False`` on any failure.
    All blocking I/O is shunted to a thread executor.
    """
    db_path = os.path.expandvars(os.path.expanduser(db_path))

    if not os.path.exists(db_path):
        logger.warning("checkpoint_wal: db not found: %s", db_path)
        return False

    try:

        def _do_checkpoint() -> bool:
            conn = sqlite3.connect(db_path, timeout=10)
            try:
                cursor = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                row = cursor.fetchone()
                if row is not None:
                    code, total, checkpointed = row
                    logger.info(
                        "checkpoint_wal: code=%s total=%s checkpointed=%s",
                        code,
                        total,
                        checkpointed,
                    )
                return True
            finally:
                conn.close()

        return await asyncio.to_thread(_do_checkpoint)
    except Exception as exc:
        logger.exception("checkpoint_wal failed for %s: %s", db_path, exc)
        return False
