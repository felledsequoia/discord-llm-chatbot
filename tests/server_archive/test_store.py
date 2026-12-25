from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace
from typing import Never

import pytest

from bot.server_archive import schema
from bot.server_archive.ingestion_queue import ArchiveIngestionQueue
from bot.server_archive.models import (
    ArchiveAttachment,
    ArchiveChannel,
    ArchiveGuild,
    ArchiveMention,
    ArchiveMessage,
    ArchiveMessageBundle,
    ArchiveUser,
)
from bot.server_archive.service import ServerArchiveService
from bot.server_archive.store import ServerArchiveStore


@pytest.fixture
def bundle_factory():
    def _make(
        message_id: str,
        content: str,
        guild_id: str = "1",
        channel_id: str = "10",
        author_id: str = "20",
    ):
        guild = ArchiveGuild(guild_id=guild_id, name="guild")
        channel = ArchiveChannel(channel_id=channel_id, guild_id=guild_id, name="general", type="text")
        author = ArchiveUser(user_id=author_id, username="alice", display_name="Alice")
        message = ArchiveMessage(
            message_id=message_id,
            guild_id=guild_id,
            channel_id=channel_id,
            thread_id=None,
            author_id=author_id,
            content=content,
            clean_content=content,
            created_at="2026-05-08T00:00:00+00:00",
            jump_url=f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}",
        )
        return ArchiveMessageBundle(
            guild=guild,
            channel=channel,
            author=author,
            message=message,
            attachments=(
                ArchiveAttachment(
                    attachment_id=f"a-{message_id}",
                    message_id=message_id,
                    filename="x.txt",
                    url="https://cdn.example/x.txt",
                ),
            ),
            mentions=(ArchiveMention(message_id=message_id, mentioned_user_id="99"),),
        )

    return _make


@pytest.mark.asyncio
async def test_schema_bootstrap_idempotent_and_wal(tmp_path) -> None:
    store = ServerArchiveStore(tmp_path / "archive.sqlite3")
    await store.initialize()
    await store.initialize()
    conn = sqlite3.connect(store.sqlite_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='archive_messages'").fetchone()
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='archive_messages_fts'").fetchone()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_distiller_tables_are_lazy_created_for_existing_db(tmp_path) -> None:
    db_path = tmp_path / "archive.sqlite3"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA user_version=1")
        conn.commit()
    finally:
        conn.close()

    store = ServerArchiveStore(db_path)
    await store.initialize()
    await store.start_distiller_run("run-1", started_at="2026-05-09T00:00:00+00:00")
    latest = await store.latest_distiller_run()
    assert latest is not None
    assert latest["run_id"] == "run-1"


@pytest.mark.asyncio
async def test_message_attachment_and_fts_search(tmp_path, bundle_factory) -> None:
    store = ServerArchiveStore(tmp_path / "archive.sqlite3")
    await store.initialize()
    await store.upsert_bundle(bundle_factory("100", "hello archive search world"))
    await store.upsert_bundle(bundle_factory("101", "completely different text"))

    counts = await store.counts(guild_id="1")
    assert counts["messages"] == 2
    assert counts["attachments"] == 2
    assert counts["mentions"] == 2

    results = await store.search("archive search", guild_id="1", limit=5)
    assert results
    assert results[0].message_id == "100"
    assert "archive search" in (results[0].clean_content or results[0].content)


@pytest.mark.asyncio
async def test_delete_tombstone_excludes_from_search(tmp_path, bundle_factory) -> None:
    store = ServerArchiveStore(tmp_path / "archive.sqlite3")
    await store.initialize()
    await store.upsert_bundle(bundle_factory("200", "searchable tombstone message"))
    assert await store.soft_delete_messages(["200"]) == 1
    results = await store.search("searchable", guild_id="1", limit=5)
    assert all(result.message_id != "200" for result in results)


@pytest.mark.asyncio
async def test_search_is_guild_scoped_and_limit_is_enforced(tmp_path, bundle_factory) -> None:
    store = ServerArchiveStore(tmp_path / "archive.sqlite3")
    await store.initialize()
    await store.upsert_bundles([bundle_factory(str(idx), f"needle {idx}", guild_id="1" if idx < 60 else "2", channel_id=str(10 + idx)) for idx in range(70)])
    results = await store.search("needle", guild_id="1", limit=1000)
    assert len(results) == 50
    assert all(result.guild_id == "1" for result in results)


@pytest.mark.asyncio
async def test_queue_full_drops_writes_without_blocking(bundle_factory) -> None:
    seen = []

    async def persist(batch) -> None:
        seen.append([item.message.message_id for item in batch])
        await asyncio.sleep(0.05)

    queue = ArchiveIngestionQueue(persist, max_size=1, workers=1, batch_size=1, enabled=True)
    assert await queue.enqueue(bundle_factory("1", "one"))
    assert await queue.enqueue(bundle_factory("2", "two")) is False
    assert queue.stats.dropped == 1


@pytest.mark.asyncio
async def test_live_tail_ignores_dm_and_bot_messages(monkeypatch, tmp_path) -> None:
    cfg = {
        "SERVER_ARCHIVE_ENABLE": True,
        "SERVER_ARCHIVE_DB_PATH": str(tmp_path / "archive.sqlite3"),
        "SERVER_ARCHIVE_QUEUE_MAX": 10,
        "SERVER_ARCHIVE_BATCH_SIZE": 1,
        "SERVER_ARCHIVE_SEARCH_LIMIT": 5,
        "SERVER_ARCHIVE_ADMIN_ONLY": True,
        "SERVER_ARCHIVE_SYNC_ON_START": False,
        "SERVER_ARCHIVE_LIVE_TAIL": True,
        "SERVER_ARCHIVE_MAX_MESSAGE_CHARS": 8000,
        "SERVER_ARCHIVE_INCLUDE_BOT_MESSAGES": False,
    }
    import bot.server_archive.service as service_module

    monkeypatch.setattr(service_module, "load_config", lambda: cfg)
    service = ServerArchiveService(bot=None)
    await service.start()
    try:
        dm_message = SimpleNamespace(
            id=100,
            guild=None,
            channel=SimpleNamespace(id=1),
            author=SimpleNamespace(id=2, bot=False),
            content="hello",
            attachments=[],
        )
        bot_message = SimpleNamespace(
            id=101,
            guild=SimpleNamespace(id=1),
            channel=SimpleNamespace(id=2),
            author=SimpleNamespace(id=3, bot=True),
            content="hello",
            attachments=[],
        )
        assert await service.enqueue_live_message(dm_message) is False
        assert await service.enqueue_live_message(bot_message) is False
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_full_sync_does_not_start_twice(monkeypatch, tmp_path) -> None:
    cfg = {
        "SERVER_ARCHIVE_ENABLE": True,
        "SERVER_ARCHIVE_DB_PATH": str(tmp_path / "archive.sqlite3"),
        "SERVER_ARCHIVE_QUEUE_MAX": 10,
        "SERVER_ARCHIVE_BATCH_SIZE": 1,
        "SERVER_ARCHIVE_SEARCH_LIMIT": 5,
        "SERVER_ARCHIVE_ADMIN_ONLY": True,
        "SERVER_ARCHIVE_SYNC_ON_START": False,
        "SERVER_ARCHIVE_LIVE_TAIL": True,
        "SERVER_ARCHIVE_MAX_MESSAGE_CHARS": 8000,
        "SERVER_ARCHIVE_INCLUDE_BOT_MESSAGES": False,
    }
    import bot.server_archive.service as service_module

    monkeypatch.setattr(service_module, "load_config", lambda: cfg)
    service = ServerArchiveService(bot=None)
    await service.start()

    async def slow_sync(store, guild, **_kwargs) -> int:
        await asyncio.sleep(0.2)
        return 1

    monkeypatch.setattr(service_module, "_sync_guild_archive", slow_sync)
    guild = SimpleNamespace(id=123, text_channels=[], threads=[])
    first = asyncio.create_task(service.sync_guild(guild))
    await asyncio.sleep(0.01)
    second = await service.sync_guild(guild)
    assert second == 0
    await first
    await service.stop()


@pytest.mark.asyncio
async def test_permission_errors_are_logged_and_skipped(tmp_path) -> None:
    store = ServerArchiveStore(tmp_path / "archive.sqlite3")
    await store.initialize()

    class PermissionErrorHistory:
        async def history(self, **kwargs) -> Never:
            msg = "forbidden"
            raise PermissionError(msg)

    guild = SimpleNamespace(id=1, text_channels=[PermissionErrorHistory()], threads=[])
    result = await __import__("bot.server_archive.sync", fromlist=["sync_guild_archive"]).sync_guild_archive(store, guild)
    assert result == 0


@pytest.mark.asyncio
async def test_search_filters_by_author_name(tmp_path, bundle_factory) -> None:
    store = ServerArchiveStore(tmp_path / "archive.sqlite3")
    await store.initialize()
    await store.upsert_bundle(bundle_factory("300", "knicks trade talk"))
    other = bundle_factory("301", "knicks trade rumours", author_id="21")
    other = ArchiveMessageBundle(
        guild=other.guild,
        channel=other.channel,
        author=ArchiveUser(user_id="21", username="dre_bk", display_name="Dre"),
        message=other.message,
        attachments=other.attachments,
        mentions=other.mentions,
    )
    await store.upsert_bundle(other)
    results = await store.search("knicks trade", guild_id="1", limit=5, author_name="dre")
    assert [r.message_id for r in results] == ["301"]
    assert len(await store.search("knicks trade", guild_id="1", limit=5)) == 2


async def _found(store: ServerArchiveStore, query: str) -> list[str]:
    return [result.message_id for result in await store.search(query, guild_id="1")]


def _scalar(path, sql: str):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(sql).fetchone()[0]
    finally:
        conn.close()


async def _archive_left_by_v2(path, bundles) -> None:
    """Version 2 on a SQLite without FTS5: an ordinary table where the search index belongs."""
    store = ServerArchiveStore(path)
    await store.upsert_bundles(bundles)
    await store.close()
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            DROP TABLE archive_messages_fts;
            DROP INDEX idx_archive_messages_scope;
            CREATE TABLE archive_messages_fts (message_id TEXT PRIMARY KEY, guild_id TEXT NOT NULL, content TEXT NOT NULL);
            INSERT INTO archive_messages_fts SELECT message_id, guild_id, content FROM archive_messages;
            PRAGMA user_version=2;
            """,
        )
    finally:
        conn.close()


async def test_v2_upgrade_makes_old_messages_searchable(tmp_path, bundle_factory) -> None:
    path = tmp_path / "archive.sqlite3"
    await _archive_left_by_v2(path, [bundle_factory("100", "knicks trade talk"), bundle_factory("101", "knicks deleted talk")])
    conn = sqlite3.connect(path)
    conn.execute("UPDATE archive_messages SET deleted_at = '2026-05-09' WHERE message_id = '101'")
    conn.commit()
    conn.close()

    store = ServerArchiveStore(path)
    assert await _found(store, "knicks") == ["100"]
    assert (await store.counts())["indexed_messages"] == 1
    await store.close()


async def test_failed_upgrade_keeps_the_old_archive_and_is_retried(tmp_path, bundle_factory, monkeypatch) -> None:
    path = tmp_path / "archive.sqlite3"
    await _archive_left_by_v2(path, [bundle_factory("100", "knicks trade talk")])
    store = ServerArchiveStore(path)
    with monkeypatch.context() as patch:
        patch.setattr(schema, "_FILL_SEARCH_INDEX", "INSERT INTO nowhere VALUES (1)")
        with pytest.raises(sqlite3.OperationalError):
            await store.initialize()
    assert _scalar(path, "PRAGMA user_version") == 2
    assert _scalar(path, "SELECT content FROM archive_messages_fts") == "knicks trade talk"
    assert await _found(store, "knicks") == ["100"]
    await store.close()


@pytest.mark.parametrize("query", ["knicks-trade", "https://x.com/a.b", "x.com", "AND", "content:knicks", "knicks AND", "don't", "(knicks"])
async def test_search_treats_query_syntax_as_text(tmp_path, bundle_factory, query) -> None:
    store = ServerArchiveStore(tmp_path / "archive.sqlite3")
    await store.upsert_bundle(bundle_factory("100", "(knicks content:knicks knicks-trade AND https://x.com/a.b don't"))
    await store.upsert_bundle(bundle_factory("101", "something else"))
    assert await _found(store, query) == ["100"]
    await store.close()


@pytest.mark.parametrize("message_id", ["1156692144740892796", "not-a-snowflake"])
async def test_edit_replaces_and_delete_removes_the_search_entry(tmp_path, bundle_factory, message_id) -> None:
    store = ServerArchiveStore(tmp_path / "archive.sqlite3")
    await store.upsert_bundle(bundle_factory(message_id, "original words"))
    await store.upsert_bundle(bundle_factory(message_id, "edited words"))
    assert await _found(store, "original") == []
    assert await _found(store, "edited") == [message_id]
    assert (await store.counts())["indexed_messages"] == 1
    assert await store.delete_message(message_id)
    assert (await store.counts())["indexed_messages"] == 0
    await store.close()


async def test_archive_works_without_fts5(tmp_path, bundle_factory, monkeypatch) -> None:
    path = tmp_path / "archive.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(schema, "_has_fts5", lambda _conn: False)
        store = ServerArchiveStore(path)
        await store.upsert_bundle(bundle_factory("100", "knicks trade talk"))
        await store.upsert_bundle(bundle_factory("101", "knicks deleted talk"))
        assert await store.soft_delete_messages(["101"]) == 1
        assert await _found(store, "knicks") == ["100"]
        await store.close()
    # Same archive once FTS5 is available: the index is built from what was stored meanwhile.
    store = ServerArchiveStore(path)
    assert await _found(store, "talk knicks") == ["100"]
    await store.close()


async def test_connection_is_held_between_calls_and_released_on_close(tmp_path, bundle_factory) -> None:
    store = ServerArchiveStore(tmp_path / "archive.sqlite3")
    wal = tmp_path / "archive.sqlite3-wal"
    await store.upsert_bundle(bundle_factory("100", "one"))
    assert wal.exists()  # SQLite deletes it when the last connection closes
    await store.close()
    assert not wal.exists()
    await store.upsert_bundle(bundle_factory("101", "two"))
    assert (await store.counts())["messages"] == 2
    await store.close()
