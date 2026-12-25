"""Tests for bot/maintenance/diagnostics.py."""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from bot.maintenance.diagnostics import checkpoint_wal, get_storage_status

if TYPE_CHECKING:
    from pathlib import Path


async def test_storage_status_measures_the_configured_places(tmp_path: Path, monkeypatch) -> None:
    """The paths were fixed in the code, and two of them were wrong."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "elsewhere.db").write_bytes(b"x" * 2048)
    (tmp_path / "index").mkdir()
    (tmp_path / "index" / "vectors.bin").write_bytes(b"x" * 1024)
    monkeypatch.setenv("RAG_DB_PATH", str(tmp_path / "index"))
    disk = SimpleNamespace(total=1000, free=20)
    monkeypatch.setattr("bot.maintenance.diagnostics.shutil.disk_usage", lambda path: disk)
    report = await get_storage_status({"PERSISTENT_MEMORY_SQLITE_PATH": str(tmp_path / "elsewhere.db"), "SERVER_ARCHIVE_DB_PATH": "gone.db"})
    assert report.splitlines() == ["memory DB: 2.0 KB", "ChromaDB: 1.0 KB", "⚠️ disk 98% full, 20 B left"]
    disk.free = 500
    assert "disk" not in await get_storage_status({})


class TestCheckpointWAL:
    @pytest.mark.asyncio
    async def test_returns_false_for_nonexistent_db(self, tmp_path: Path) -> None:
        """checkpoint_wal should return False when the database file does not exist."""
        fake_db = str(tmp_path / "nonexistent.sqlite3")
        result = await checkpoint_wal(fake_db)
        assert result is False

    @pytest.mark.asyncio
    async def test_returns_true_for_valid_db(self, tmp_path: Path) -> None:
        """checkpoint_wal should succeed on a valid SQLite database."""
        db_path = str(tmp_path / "test.sqlite3")
        # Create a minimal database
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY)")
            conn.execute("INSERT INTO t DEFAULT VALUES")
            conn.commit()
        finally:
            conn.close()
        result = await checkpoint_wal(db_path)
        assert result is True
