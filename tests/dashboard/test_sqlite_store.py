"""The stores hold a connection open: closing the last one made every write wait for the disk."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bot.dashboard.audit_store import AuditStore
from bot.dashboard.backfill import BackfillJobStore
from bot.dashboard.dm_store import DMStore
from bot.dashboard.message_store import MessageStore

if TYPE_CHECKING:
    from pathlib import Path

WRITES = {
    AuditStore: lambda s: s.record(event_type="x", result="success"),
    BackfillJobStore: lambda s: s.create_job(target_type="channel", target_id="1"),
    DMStore: lambda s: s.upsert_user(user_id=1, username="ann"),
    MessageStore: lambda s: s.insert_message(discord_message_id=1, channel_id=2, content="hi", author_id=3),
}


@pytest.mark.parametrize("kind", WRITES, ids=lambda kind: kind.__name__)
async def test_a_write_leaves_the_log_in_place_until_the_store_closes(tmp_path: Path, kind: type) -> None:
    log = tmp_path / "store.db-wal"
    store = kind(str(tmp_path / "store.db"))
    for _ in range(2):  # a closed store opens again
        await WRITES[kind](store)
        assert log.exists()
        await store.close()
        assert not log.exists()
