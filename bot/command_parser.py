"""Parses raw Discord messages to identify commands and extract clean content,
enforcing strict context rules for guilds vs. DMs.
"""

import logging
import os
import re

import discord
from discord.ext import commands

from .types import Command, ParsedCommand

logger = logging.getLogger(__name__)

# Maps the raw command string to the Command enum
COMMAND_MAP = {
    "!ping": Command.PING,
    "!help": Command.HELP,
    "!status": Command.STATUS,
    "!feature": Command.FEATURE,
    "!index": Command.INDEX,
    "!chat": Command.CHAT,
    "!search": Command.SEARCH,
    "!tts": Command.TTS,
    "!speak": Command.SPEAK,
    "!say": Command.SAY,
    "!memory-add": Command.MEMORY_ADD,
    "!memory-del": Command.MEMORY_DEL,
    "!memory-show": Command.MEMORY_SHOW,
    "!memory-wipe": Command.MEMORY_WIPE,
    "!rag": Command.RAG,
    "!rag bootstrap": Command.RAG_BOOTSTRAP,
    "!rag search": Command.RAG_SEARCH,
    "!rag status": Command.RAG_STATUS,
    "!alert": Command.ALERT,
    "!img": Command.IMG,
    "!image": Command.IMG,
}


def command_prefixes() -> list[str]:
    """What BOT_PREFIX sets: one prefix, or more with commas between them."""
    return [prefix.strip() for prefix in os.getenv("BOT_PREFIX", "!").split(",") if prefix.strip()]


def command_name(text: str) -> str:
    """ "img" for "!Img a cat", and "" for talk like "!!! wow". ``text`` comes without a mention of the bot in front."""
    word = (text.split(maxsplit=1) or [""])[0].lower()
    names = (word.removeprefix(prefix) for prefix in command_prefixes() if word.startswith(prefix))
    return next((name for name in names if name[:1].isalnum()), "")


def is_command(text: str, bot: commands.Bot) -> bool:
    """True when ``text`` starts with a command that the bot has. "!wow" is talk, or a command of another bot."""
    name = command_name(text)
    return bool(name) and (f"!{name}" in COMMAND_MAP or bot.get_command(name) is not None)


def usage(command: commands.Command) -> str:
    """How to type ``command``. For a group: how to type each of its commands."""
    if isinstance(command, commands.Group):
        return "\n".join(f"{usage(each)} {each.short_doc}" for each in sorted(command.commands, key=lambda each: each.name))
    return f"`{command_prefixes()[0]}{command.qualified_name} {command.signature}".rstrip() + "`"


def parse_command(message: discord.Message, bot: commands.Bot) -> ParsedCommand | None:
    """Parses a message to determine if it's an explicit command.

    This function ONLY identifies commands that start with a prefix. It does not handle
    routing logic for DMs or mentions; that is the responsibility of the Router.

    Args:
        message: The discord.Message object to parse.
        bot: The bot instance (currently unused, kept for API consistency).

    Returns:
        A ParsedCommand object if a known command is found, otherwise None.

    """
    raw_content = (message.content or "").strip()

    # Remove bot mention from the beginning of the message to isolate the command
    mention_pattern = rf"^<@!?{bot.user.id}>\s*"
    mentioned_me = bool(re.match(mention_pattern, raw_content))
    content = re.sub(mention_pattern, "", raw_content)

    is_dm = isinstance(message.channel, discord.DMChannel)

    # Ignore empty content after mention stripping
    if not content:
        return None

    # Guild messages must explicitly mention the bot to trigger command parsing
    if not is_dm and not mentioned_me:
        return None

    name = command_name(content)
    if not name:
        # Treat plain DM messages or direct mentions as chat commands for a smoother UX
        return ParsedCommand(command=Command.CHAT, cleaned_content=content)

    parts = content.split(maxsplit=1)
    remaining_content = parts[1] if len(parts) > 1 else ""
    command = COMMAND_MAP.get(f"!{name}")

    if command:
        # A known command was found.
        logger.debug(
            f"Parsed command: {command.name} with content: '{remaining_content[:50]}...'",
            extra={"subsys": "parser", "event": "command.found"},
        )
        return ParsedCommand(command=command, cleaned_content=remaining_content.strip())

    # An unknown command was found, ignore it.
    logger.debug(
        f"Ignoring unknown command: {name}",
        extra={"subsys": "parser", "event": "command.unknown"},
    )
    return None
