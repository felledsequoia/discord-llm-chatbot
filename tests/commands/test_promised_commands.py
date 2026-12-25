"""Every command the help card and the docs tell people to use must exist. [CA]

The chat-history commands were promised in all three places for over a year while their cog was
missing from the load list, so nobody could opt out or reset anything.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.ext import commands

from bot.command_parser import COMMAND_MAP
from bot.core.bot import COMMAND_COGS

ROOT = Path(__file__).parents[2]
PROMISES = ("bot/capability_card.py", "docs/COMMANDS.md", "README.md")


async def _bot_with_every_cog() -> commands.Bot:
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none(), help_command=None)
    bot.config, bot.router, bot.tts_manager = {}, MagicMock(), MagicMock()
    # Without a login the reminders fail at once, which is only reported later, in the middle of another test.
    with patch("bot.commands.rag_commands.get_hybrid_search", AsyncMock()), patch("bot.reminders.scheduler.ReminderScheduler.start"):
        for module, _cog in COMMAND_COGS:
            await importlib.import_module(f"bot.commands.{module}").setup(bot)
    return bot


def _missing(text: str, bot: commands.Bot) -> set[str]:
    """The `!command` and `!group subcommand` names in ``text`` that the bot does not have."""
    missing = set()
    for name, word in re.findall(r"`!([a-z][\w-]*)(?: ([a-z][\w/|-]*))?", text):
        command = bot.get_command(name)
        if command is None:
            missing |= {f"!{name}"} - COMMAND_MAP.keys()  # those the router answers itself
        elif isinstance(command, commands.Group) and word and not command.clean_params:
            missing |= {f"!{name} {sub}" for sub in re.split(r"[/|]", word) if command.get_command(sub) is None}
    return missing


async def test_promised_commands_exist() -> None:
    bot = await _bot_with_every_cog()
    assert _missing("`!nope`, `!rag nope <x>`, `!rag status|nah`, `!tts any words`, `!ping`, `!img cat`", bot) == {"!nope", "!rag nope", "!rag nah"}
    assert {source: _missing((ROOT / source).read_text(), bot) for source in PROMISES} == {source: set() for source in PROMISES}
