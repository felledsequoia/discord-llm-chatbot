"""The chat-history commands do what they tell people, with a real store behind them. [SFT][CA]"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from bot.commands.context_commands import ContextCommands
from bot.memory import enhanced_context_manager as store_module
from bot.memory.enhanced_context_manager import EnhancedContextManager

SAM, KIM = 11, 22


def _message(text: str, author: int, message_id: int, channel_id: int = 5):
    channel = MagicMock(spec=discord.TextChannel, id=channel_id, parent=None)
    return SimpleNamespace(
        id=message_id,
        content=text,
        author=SimpleNamespace(id=author, display_name=f"user-{author}"),
        channel=channel,
        guild=SimpleNamespace(id=7),
        reference=None,
        attachments=[],
        created_at=discord.utils.utcnow(),
        reply=AsyncMock(),
    )


@pytest.fixture
async def cog(tmp_path) -> ContextCommands:
    """The commands, in a server where sam and kim have just talked in channel 5 and sam in channel 6."""
    bot = SimpleNamespace(get_user=lambda uid: SimpleNamespace(display_name=f"user-{uid}"))
    bot.enhanced_context_manager = EnhancedContextManager(bot, filepath=str(tmp_path / "chats.json"), history_window=10)
    for message in (_message("i hate pizza", SAM, 1), _message("my train is late", KIM, 2), _message("elsewhere", SAM, 3, channel_id=6)):
        await bot.enhanced_context_manager.append_message(message)
    return ContextCommands(bot)


async def _run(cog: ContextCommands, command: str, author: int = SAM) -> str:
    """Send a command the way bot.core does (stored first, then run) and return the answer."""
    message = _message(f"!{command}", author, 90)
    await cog.bot.enhanced_context_manager.append_message(message)
    await getattr(cog, command).callback(cog, SimpleNamespace(message=message))
    message.reply.assert_awaited_once()
    return message.reply.await_args.args[0]


def _seen_by_kim(cog: ContextCommands, channel_id: int = 5) -> str:
    """The history the model gets with kim's next message."""
    return cog.bot.enhanced_context_manager.history_before(_message("and now?", KIM, 99, channel_id))


async def test_reset_clears_this_chat(cog) -> None:
    assert "pizza" in _seen_by_kim(cog)
    answer = await _run(cog, "context_reset")
    assert _seen_by_kim(cog) == ""
    assert "elsewhere" in _seen_by_kim(cog, channel_id=6)
    assert "Discord itself" in answer  # what a reset cannot clear


async def test_opting_out_and_back_in(cog) -> None:
    answer = await _run(cog, "privacy_optout")
    assert "pizza" not in _seen_by_kim(cog)
    assert "train" in _seen_by_kim(cog)
    assert _seen_by_kim(cog, channel_id=6) == ""
    for elsewhere in ("Discord itself", "!memory-disable", "archive", "dashboard", "!privacy_optin"):  # what it does not cover, and the way back
        assert elsewhere in answer
    assert "restart" not in answer
    assert "not stored" in await _run(cog, "context_stats")

    await _run(cog, "privacy_optin")
    await cog.bot.enhanced_context_manager.append_message(_message("i like soup", SAM, 4))
    assert "soup" in _seen_by_kim(cog)


async def test_opting_out_says_so_when_it_could_not_be_saved(cog, monkeypatch) -> None:
    monkeypatch.setattr(store_module, "write_json_atomic", AsyncMock(side_effect=OSError(28, "No space left on device")))
    assert "only lasts until I restart" in await _run(cog, "privacy_optout")
    assert "pizza" not in _seen_by_kim(cog)


async def test_stats_are_about_this_chat(cog) -> None:
    answer = await _run(cog, "context_stats", author=KIM)
    assert "3 of at most 10 messages, 2 of them yours" in answer  # sam's, kim's and the command itself
    assert "240 minutes" in answer


async def test_help_names_every_command_and_is_honest_about_dms(cog) -> None:
    answer = await _run(cog, "context_help")
    for command in cog.get_commands():
        assert f"!{command.name}" in answer or command.name == "context_help"
    assert "never saved" not in answer
    assert "dashboard" in answer
