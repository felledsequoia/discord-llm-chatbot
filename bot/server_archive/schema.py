"""Schema, upgrades and search index of the raw server archive. [REH][PA]"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import time

logger = logging.getLogger(__name__)

# v2: archive_users.avatar. v3: lookup indexes, search index rebuilt as FTS5 keyed by message id.
SCHEMA_VERSION = 3
_MAX_ROWID = 2**63 - 1

_TABLES = (
    """
    CREATE TABLE IF NOT EXISTS archive_guilds (
        guild_id TEXT PRIMARY KEY,
        name TEXT,
        icon_url TEXT,
        first_seen_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS archive_channels (
        channel_id TEXT PRIMARY KEY,
        guild_id TEXT NOT NULL,
        parent_id TEXT,
        name TEXT,
        type TEXT,
        archived_at TEXT NOT NULL,
        last_synced_message_id TEXT,
        last_synced_at TEXT,
        FOREIGN KEY (guild_id) REFERENCES archive_guilds(guild_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS archive_threads (
        thread_id TEXT PRIMARY KEY,
        guild_id TEXT NOT NULL,
        parent_channel_id TEXT NOT NULL,
        name TEXT,
        archived_at TEXT NOT NULL,
        last_synced_message_id TEXT,
        last_synced_at TEXT,
        FOREIGN KEY (guild_id) REFERENCES archive_guilds(guild_id) ON DELETE CASCADE,
        FOREIGN KEY (parent_channel_id) REFERENCES archive_channels(channel_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS archive_users (
        user_id TEXT PRIMARY KEY,
        username TEXT,
        global_name TEXT,
        display_name TEXT,
        bot INTEGER NOT NULL DEFAULT 0,
        last_seen_at TEXT NOT NULL,
        avatar TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS archive_messages (
        message_id TEXT PRIMARY KEY,
        guild_id TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        thread_id TEXT,
        author_id TEXT NOT NULL,
        content TEXT NOT NULL DEFAULT '',
        clean_content TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        edited_at TEXT,
        deleted_at TEXT,
        jump_url TEXT,
        reply_to_message_id TEXT,
        has_attachments INTEGER NOT NULL DEFAULT 0,
        has_embeds INTEGER NOT NULL DEFAULT 0,
        metadata_json TEXT NOT NULL DEFAULT '{}',
        FOREIGN KEY (guild_id) REFERENCES archive_guilds(guild_id) ON DELETE CASCADE,
        FOREIGN KEY (channel_id) REFERENCES archive_channels(channel_id) ON DELETE CASCADE,
        FOREIGN KEY (thread_id) REFERENCES archive_threads(thread_id) ON DELETE CASCADE,
        FOREIGN KEY (author_id) REFERENCES archive_users(user_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS archive_attachments (
        attachment_id TEXT PRIMARY KEY,
        message_id TEXT NOT NULL,
        filename TEXT,
        content_type TEXT,
        size INTEGER,
        url TEXT,
        proxy_url TEXT,
        FOREIGN KEY (message_id) REFERENCES archive_messages(message_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS archive_mentions (
        message_id TEXT NOT NULL,
        mentioned_user_id TEXT NOT NULL,
        PRIMARY KEY(message_id, mentioned_user_id),
        FOREIGN KEY (message_id) REFERENCES archive_messages(message_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS archive_sync_state (
        scope_key TEXT PRIMARY KEY,
        guild_id TEXT NOT NULL,
        channel_id TEXT,
        thread_id TEXT,
        last_message_id TEXT,
        last_synced_at TEXT,
        status TEXT NOT NULL DEFAULT 'idle',
        error TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_distiller_state (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id TEXT NOT NULL,
        channel_id TEXT,
        thread_id TEXT,
        author_id TEXT,
        last_processed_message_id TEXT,
        last_processed_created_at TEXT,
        updated_at TEXT NOT NULL,
        error TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_distiller_runs (
        run_id TEXT PRIMARY KEY,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        scanned_count INTEGER NOT NULL DEFAULT 0,
        candidate_count INTEGER NOT NULL DEFAULT 0,
        accepted_count INTEGER NOT NULL DEFAULT 0,
        rejected_count INTEGER NOT NULL DEFAULT 0,
        merged_count INTEGER NOT NULL DEFAULT 0,
        error TEXT
    )
    """,
)

# The partial indexes only serve queries that say ``deleted_at IS NULL``.
_INDEXES = (
    # Distiller: which scopes have unread messages, and a scope's next messages in order.
    """
    CREATE INDEX IF NOT EXISTS idx_archive_messages_scope
    ON archive_messages(guild_id, author_id, channel_id, thread_id, created_at, message_id) WHERE deleted_at IS NULL
    """,
    # Dashboard: newest messages of one channel.
    "CREATE INDEX IF NOT EXISTS idx_archive_messages_channel ON archive_messages(channel_id, created_at) WHERE deleted_at IS NULL",
    # Every message write clears that message's attachments first.
    "CREATE INDEX IF NOT EXISTS idx_archive_attachments_message ON archive_attachments(message_id)",
    "CREATE INDEX IF NOT EXISTS idx_memory_distiller_state_scope ON memory_distiller_state(guild_id, author_id, channel_id, thread_id)",
)

_CREATE_SEARCH_INDEX = """
    CREATE VIRTUAL TABLE archive_messages_fts USING fts5(
        message_id UNINDEXED,
        guild_id UNINDEXED,
        channel_id UNINDEXED,
        thread_id UNINDEXED,
        author_id UNINDEXED,
        content,
        clean_content,
        author_display,
        created_at UNINDEXED,
        tokenize='unicode61'
    )
"""

_FILL_SEARCH_INDEX = """
    INSERT INTO archive_messages_fts(
        rowid, message_id, guild_id, channel_id, thread_id, author_id,
        content, clean_content, author_display, created_at
    )
    SELECT
        search_rowid(m.message_id), m.message_id, m.guild_id, m.channel_id, m.thread_id, m.author_id,
        m.content, m.clean_content,
        COALESCE(NULLIF(u.display_name, ''), NULLIF(u.global_name, ''), u.username, ''), m.created_at
    FROM archive_messages AS m
    LEFT JOIN archive_users AS u ON u.user_id = m.author_id
    WHERE m.deleted_at IS NULL
"""


def search_rowid(message_id: str) -> int:
    """Search-index row of a message: its Discord id, hashed to a negative number if not numeric.

    FTS5 finds a row directly only by rowid. By ``message_id`` it reads the whole index.
    """
    if message_id.isdecimal() and int(message_id) <= _MAX_ROWID:
        return int(message_id)
    digest = hashlib.sha256(message_id.encode()).digest()
    return -1 - (int.from_bytes(digest[:8], "big") >> 1)


def prepare(conn: sqlite3.Connection) -> bool:
    """Create or upgrade the archive. Returns whether full-text search is available.

    One transaction: an upgrade killed half-way leaves the previous schema intact.
    """
    started = time.perf_counter()
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        outdated = version < SCHEMA_VERSION
        if outdated:
            _log("Server archive schema upgrade started", "archive_schema_upgrade_started", version)
            _upgrade_tables(conn)
        searchable = _open_search_index(conn, rebuild=outdated)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    if outdated:
        # The upgrade's WAL is about as large as the archive and would stay on disk until the bot stops.
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        _log("Server archive schema ready", "archive_schema_bootstrap", version, seconds=round(time.perf_counter() - started, 1))
    elif version > SCHEMA_VERSION:
        _log("Server archive database schema is newer than this code supports", "archive_schema_version_ahead", version, level=logging.WARNING)
    return searchable


def _upgrade_tables(conn: sqlite3.Connection) -> None:
    for statement in (*_TABLES, *_INDEXES):
        conn.execute(statement)
    if "avatar" not in {row[1] for row in conn.execute("PRAGMA table_info(archive_users)")}:
        conn.execute("ALTER TABLE archive_users ADD COLUMN avatar TEXT")
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def _open_search_index(conn: sqlite3.Connection, *, rebuild: bool) -> bool:
    """Make sure ``archive_messages_fts`` is an FTS5 index, filling it from the messages if it is not."""
    if not _has_fts5(conn):
        logger.warning(
            "SQLite has no FTS5: archive search uses slow substring matching",
            extra={"subsys": "server_archive", "event": "archive_fts5_missing"},
        )
        return False
    table = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'archive_messages_fts'").fetchone()
    # v2 created a plain table of this name when FTS5 was missing, and every search then failed.
    if not rebuild and table is not None and "using fts5" in str(table[0]).lower():
        return True
    conn.execute("DROP TABLE IF EXISTS archive_messages_fts")
    conn.execute(_CREATE_SEARCH_INDEX)
    conn.create_function("search_rowid", 1, search_rowid, deterministic=True)
    conn.execute(_FILL_SEARCH_INDEX)
    return True


def _has_fts5(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("CREATE VIRTUAL TABLE temp.fts5_probe USING fts5(x)")
    except sqlite3.OperationalError as exc:
        if "fts5" not in str(exc).lower():
            raise
        return False
    conn.execute("DROP TABLE temp.fts5_probe")
    return True


def _log(message: str, event: str, version: int, *, level: int = logging.INFO, **detail: float) -> None:
    logger.log(
        level,
        message,
        extra={
            "subsys": "server_archive",
            "event": event,
            "detail": {"version": version, "code": SCHEMA_VERSION, **detail},
        },
    )
