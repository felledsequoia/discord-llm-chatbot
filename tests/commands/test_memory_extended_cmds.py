from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from bot.commands.memory_extended_cmds import ExtendedMemoryCommands
from bot.memory.persistent_store import PersistentMemoryStore
from bot.memory.service import CuratedMemoryService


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
    # The real class, so a renamed attribute fails here instead of showing "unknown". [REH]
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
    assert shown["SQLite Store"] == "ready"


@pytest.mark.asyncio
async def test_memory_disable_and_enable_survive_a_restart(memory_cog, mock_ctx, monkeypatch, tmp_path) -> None:
    from bot.memory import profiles

    monkeypatch.setattr("bot.config.load_config", lambda: {"USER_PROFILE_DIR": tmp_path})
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


@pytest.fixture
async def sixty_memories(monkeypatch, tmp_path) -> CuratedMemoryService:
    """The user has more memories than fit into one Discord embed (25 fields, 6000 characters)."""
    service = CuratedMemoryService()
    service.enabled = True
    service.store = PersistentMemoryStore(tmp_path / "memory.db")
    for n in range(60):
        await service.add_explicit_memory(user_id="12345", text=f"i collect stamps from country number {n} " + "and more " * 30)
    monkeypatch.setattr("bot.commands.memory_extended_cmds.get_memory_service", AsyncMock(return_value=service))
    return service


@pytest.mark.parametrize("command", ["memory_review", "memories_show"])
async def test_a_long_list_fits_into_what_discord_accepts(memory_cog, mock_ctx, sixty_memories, command) -> None:
    await getattr(ExtendedMemoryCommands, command).callback(memory_cog, mock_ctx, limit=50)
    embed = mock_ctx.send.await_args.kwargs["embed"]
    assert 10 < len(embed.fields) <= 25
    assert len(embed) <= 6000


@pytest.mark.parametrize("form", ["text", "json"])
async def test_export_has_every_memory(memory_cog, mock_ctx, sixty_memories, form) -> None:
    await ExtendedMemoryCommands.memory_export.callback(memory_cog, mock_ctx, format=form)
    exported = mock_ctx.send.await_args.kwargs["file"].fp.read().decode()
    assert all(f"country number {n} " in exported for n in range(60))


async def test_forget_takes_ids_the_way_people_copy_them(memory_cog, mock_ctx, mock_bot, sixty_memories) -> None:
    first, second, *_ = await sixty_memories.list_user_memories("12345")
    mock_bot.wait_for = AsyncMock()
    await ExtendedMemoryCommands.memory_forget.callback(memory_cog, mock_ctx, memory_id=f"`{first.memory_id[:8]}`, {second.memory_id[:8].upper()}")
    left = {m.memory_id for m in await sixty_memories.list_user_memories("12345", limit=100)}
    assert len(left) == 58 and not {first.memory_id, second.memory_id} & left


@pytest.mark.parametrize("command", ["memory_disable", "memory_enable"])
async def test_a_member_is_told_where_the_switch_works(memory_cog, mock_ctx, mock_bot, command) -> None:
    mock_bot.owner_ids, mock_bot.owner_id = set(), None
    mock_ctx.author.guild_permissions.administrator = False
    await getattr(ExtendedMemoryCommands, command).callback(memory_cog, mock_ctx)
    said = mock_ctx.send.await_args.args[0]
    assert said.startswith("🔒") and "in a DM" in said
