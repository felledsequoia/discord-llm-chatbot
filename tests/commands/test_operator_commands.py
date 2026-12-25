from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from bot.commands.operator_commands import OperatorCommands
from bot.memory.persistent_store import MemoryRecord, PersistentMemoryStore
from bot.memory.service import CuratedMemoryService


@pytest.fixture
def mock_bot():
    bot = MagicMock()
    bot.config = {
        "TEXT_BACKEND": "openrouter",
    }
    bot.add_cog = AsyncMock()
    bot._active_long_running_tasks = {}
    bot.tts_manager = None
    return bot


@pytest.fixture
def operator_cog(mock_bot):
    return OperatorCommands(mock_bot)


@pytest.fixture
def mock_ctx():
    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.guild.id = 123
    ctx.reply = AsyncMock()
    ctx.send = AsyncMock()
    ctx.author = MagicMock()
    ctx.author.guild_permissions.administrator = True
    return ctx


def test_operator_commands_are_registered(operator_cog) -> None:
    command_names = {command.name for command in operator_cog.get_commands()}
    assert {"help", "status", "feature"}.issubset(command_names)


@pytest.mark.asyncio
async def test_help_command_returns_capability_embed(operator_cog, mock_ctx) -> None:
    await operator_cog.help_command.callback(operator_cog, mock_ctx)

    mock_ctx.reply.assert_called_once()
    embed = mock_ctx.reply.call_args.kwargs["embed"]
    assert isinstance(embed, discord.Embed)
    assert embed.title == "🤖 Bot Capability Card"
    assert "Chat" in embed.fields[0].value
    # fields[0] = core (indices 0-8), fields[1] = extended (9-17), fields[2] = examples
    # Search is a core capability (index 7 -> fields[0])
    all_field_values = " ".join(f.value for f in embed.fields)
    assert "!search" in all_field_values


async def _status(cog, ctx) -> dict[str, str]:
    await cog.status_command.callback(cog, ctx)
    embed = ctx.reply.call_args.kwargs["embed"]
    return {field.name: field.value for field in embed.fields}


async def test_status_reports_what_is_really_running(operator_cog, mock_ctx, monkeypatch, tmp_path) -> None:
    """Vision, memory, storage and speech were read under names nothing sets, so they always said "missing"."""
    monkeypatch.setenv("ENABLE_RAG", "false")
    service = CuratedMemoryService.__new__(CuratedMemoryService)
    service.enabled, service.store = True, PersistentMemoryStore(tmp_path / "memory.db")
    await service.store.initialize()
    blank = dict.fromkeys(field.name for field in dataclasses.fields(MemoryRecord))
    now = "2026-12-25T00:00:00+00:00"
    known = {"memory_id": "1", "user_id": "1", "context_type": "user", "text": "likes ferries", "summary": "", "importance": 1.0, "confidence": 1.0}
    await service.store.upsert_memory(MemoryRecord(**blank | known | {"created_at": now, "updated_at": now, "source": "test", "metadata_json": "{}"}))
    monkeypatch.setattr("bot.commands.operator_commands.get_memory_service", AsyncMock(return_value=service))
    bot = operator_cog.bot
    bot.config["PERSISTENT_MEMORY_SQLITE_PATH"] = str(tmp_path / "memory.db")
    bot.vision_orchestrator = SimpleNamespace(gateway=SimpleNamespace(adapter=SimpleNamespace(providers={"cloudflare": object()})))
    bot.tts_manager = SimpleNamespace(get_status=lambda: {"available": True, "engine": "edge", "warmup_status": "done"})
    bot._active_long_running_tasks = {"a": object()}

    fields = await _status(operator_cog, mock_ctx)

    assert "cloudflare" in fields["Vision"]
    assert "1 memories" in fields["Memory"]
    assert "disabled" in fields["RAG"]
    assert "model=" in fields["STT"] and "unknown" not in fields["STT"]
    assert "engine=edge" in fields["TTS"]
    assert fields["Running jobs"] == "1"
    assert "memory DB: " in fields["Storage"]


async def test_status_works_when_parts_are_off(operator_cog, mock_ctx, monkeypatch) -> None:
    monkeypatch.setattr("bot.commands.operator_commands.get_memory_service", AsyncMock(return_value=SimpleNamespace(enabled=False)))
    operator_cog.bot.vision_orchestrator = None
    mock_ctx.guild = None
    fields = await _status(operator_cog, mock_ctx)
    assert "not running" in fields["Vision"] and "not running" in fields["TTS"] and "off" in fields["Memory"]
