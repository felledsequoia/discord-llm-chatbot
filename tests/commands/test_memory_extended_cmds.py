from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from bot.commands.memory_extended_cmds import ExtendedMemoryCommands
from bot.memory.persistent_store import PersistentMemoryStore
from bot.memory.semantic_store import CuratedMemorySemanticStore


@pytest.fixture
def mock_bot():
    bot = MagicMock()
    bot.owner_ids = {12345}
    return bot


@pytest.fixture
def mock_ctx(mock_bot):
    ctx = MagicMock()
    ctx.author = MagicMock()
    ctx.author.id = 12345
    ctx.author.guild_permissions.administrator = True
    ctx.guild = MagicMock()
    ctx.guild.id = 54321
    ctx.send = AsyncMock()
    ctx.bot = mock_bot
    return ctx


@pytest.fixture
def memory_cog(mock_bot):
    return ExtendedMemoryCommands(mock_bot)


def test_memory_status_command_is_registered() -> None:
    assert isinstance(ExtendedMemoryCommands.__dict__["memory_status"], commands.Command)


@pytest.mark.asyncio
async def test_memory_status_command_sends_embed(memory_cog, mock_ctx, monkeypatch, tmp_path) -> None:
    fake_service = MagicMock()
    fake_service.enabled = True
    fake_service.queue = MagicMock()
    fake_service.queue._queue = [1, 2, 3]
    # The real classes, so a renamed attribute fails here instead of showing "unknown". [REH]
    fake_service.semantic_store = CuratedMemorySemanticStore(tmp_path / "chroma")
    fake_service.store = PersistentMemoryStore(tmp_path / "memory.db")
    await fake_service.store.initialize()

    monkeypatch.setattr(
        "bot.commands.memory_extended_cmds.get_memory_service",
        AsyncMock(return_value=fake_service),
    )

    await ExtendedMemoryCommands.__dict__["memory_status"].callback(memory_cog, mock_ctx)

    mock_ctx.send.assert_called_once()
    embed = mock_ctx.send.call_args.kwargs["embed"]
    assert isinstance(embed, discord.Embed)
    assert embed.title == "Memory Service Status"
    shown = {field.name: field.value for field in embed.fields}
    assert shown["Enabled"] == "True"
    assert shown["Vector Store"] == "initializing"
    assert shown["SQLite Store"] == "ready"


@pytest.mark.asyncio
async def test_memory_disable_and_enable_survive_a_restart(memory_cog, mock_ctx, monkeypatch, tmp_path) -> None:
    from bot.memory import profiles
    from bot.memory.service import CuratedMemoryService

    monkeypatch.setattr("bot.config.load_config", lambda: {"USER_PROFILE_DIR": tmp_path, "MAX_USER_MEMORY": 20})
    monkeypatch.setattr(profiles, "user_cache", {})
    assert CuratedMemoryService.user_allows_memory("12345") is True

    await ExtendedMemoryCommands.__dict__["memory_disable"].callback(memory_cog, mock_ctx)
    profiles.user_cache.clear()  # a restart: the choice must come back from disk
    assert "Memory is off for you" in mock_ctx.send.call_args.args[0]
    assert CuratedMemoryService.user_allows_memory("12345") is False
    assert CuratedMemoryService.user_allows_memory("999") is True

    await ExtendedMemoryCommands.__dict__["memory_enable"].callback(memory_cog, mock_ctx)
    profiles.user_cache.clear()
    assert CuratedMemoryService.user_allows_memory("12345") is True
