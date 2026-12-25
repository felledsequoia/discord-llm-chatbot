"""The chat history writes to disk in the background, never while a message is handled. [PA]

append_message() used to rewrite the whole file (with fsync) on every message. It now only marks
the store dirty; a periodic task (bot/tasks.py's context_autosave) and shutdown do the saving.

- append_message() must NOT write to disk.
- Reads must see the new message at once.
- flush_if_dirty() must save, and do nothing when nothing changed.
"""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import discord
import pytest

from bot.memory.enhanced_context_manager import EnhancedContextManager


class _FakeAuthor:
    def __init__(self, user_id: int) -> None:
        self.id = user_id


class _FakeGuild:
    def __init__(self, guild_id: int) -> None:
        self.id = guild_id


class _FakeMessage:
    def __init__(self, *, content: str, author_id: int = 111, channel_id: int = 222, guild_id: int | None = 333, is_dm: bool = False) -> None:
        self.id = 999
        self.author = _FakeAuthor(author_id)
        self.content = content
        self.created_at = datetime.now(UTC)
        self.guild = None if is_dm else _FakeGuild(guild_id)
        if is_dm:
            # isinstance(channel, discord.DMChannel) must hold for
            # EnhancedContextManager's context-key routing.
            self.channel = MagicMock(spec=discord.DMChannel)
            self.channel.id = channel_id
        else:
            channel = MagicMock(spec=discord.TextChannel)
            channel.id = channel_id
            channel.parent = None
            self.channel = channel


@pytest.fixture
def fake_bot() -> MagicMock:
    return MagicMock()


class TestEnhancedContextManagerDebounce:
    @pytest.mark.asyncio
    async def test_append_message_marks_dirty_without_writing_to_disk(self, tmp_path, fake_bot) -> None:
        filepath = tmp_path / "enhanced_context.json"
        ecm = EnhancedContextManager(fake_bot, filepath=str(filepath))

        msg = _FakeMessage(content="hello enhanced")
        await ecm.append_message(msg, role="user")

        assert ecm._dirty is True
        assert not filepath.exists(), "append_message() must not synchronously write to disk"

    @pytest.mark.asyncio
    async def test_read_after_append_message_sees_data_before_flush(self, tmp_path, fake_bot) -> None:
        filepath = tmp_path / "enhanced_context.json"
        ecm = EnhancedContextManager(fake_bot, filepath=str(filepath))

        msg = _FakeMessage(content="in-memory enhanced read check")
        await ecm.append_message(msg, role="user")

        entries = ecm.get_context_for_user(msg)
        assert len(entries) == 1
        assert entries[0].content == "in-memory enhanced read check"

    @pytest.mark.asyncio
    async def test_flush_if_dirty_persists_and_clears_flag(self, tmp_path, fake_bot) -> None:
        filepath = tmp_path / "enhanced_context.json"
        ecm = EnhancedContextManager(fake_bot, filepath=str(filepath))

        msg = _FakeMessage(content="flush enhanced me")
        await ecm.append_message(msg, role="user")

        flushed = await ecm.flush_if_dirty()

        assert flushed is True
        assert ecm._dirty is False
        assert filepath.exists()

        reopened = EnhancedContextManager(fake_bot, filepath=str(filepath))
        assert [entry.content for entry in reopened.get_context_for_user(msg)] == ["flush enhanced me"]

    @pytest.mark.asyncio
    async def test_flush_if_dirty_is_noop_when_clean(self, tmp_path, fake_bot) -> None:
        filepath = tmp_path / "enhanced_context.json"
        ecm = EnhancedContextManager(fake_bot, filepath=str(filepath))

        flushed = await ecm.flush_if_dirty()

        assert flushed is False
        assert not filepath.exists()
