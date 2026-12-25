"""Tell people why the command they typed did not run. [REH][SFT]"""

from __future__ import annotations

import math

import discord
from discord.ext import commands

from bot.command_parser import usage
from bot.core.output import safe_send
from bot.utils.logging import get_logger

logger = get_logger(__name__)

SHOWN_S = 30
FAILED = "⚠️ Something went wrong in that command. I logged it. Please try again."


def _names(permissions: list[str]) -> str:
    return ", ".join(name.replace("_", " ").title() for name in permissions)


def why_refused(command: commands.Command, error: commands.CommandError) -> str | None:
    """What the person can do about ``error``, or None when the fault is ours."""
    if isinstance(error, commands.BadArgument):
        return f"❌ {error}\nUsage: {usage(command)}"
    if isinstance(error, commands.UserInputError):
        return f"❌ Usage: {usage(command)}"
    if isinstance(error, commands.CommandOnCooldown):
        return f"⏳ This command is on cooldown. Try again in {math.ceil(error.retry_after)} seconds."
    if isinstance(error, commands.NoPrivateMessage):
        return "🔒 This command only works in a server."
    if isinstance(error, commands.MissingPermissions):
        return f"🔒 To use this command you need the permission: {_names(error.missing_permissions)}."
    if isinstance(error, commands.BotMissingPermissions):
        return f"🔒 For this command I need the permission: {_names(error.missing_permissions)}."
    if isinstance(error, commands.CheckFailure):
        return "🔒 You can't use this command."
    if isinstance(error, commands.DisabledCommand):
        return "🚧 This command is switched off."
    return None


async def on_command_error(ctx: commands.Context, error: commands.CommandError) -> None:
    """discord.py calls this for every command that did not run to its end."""
    refused = why_refused(ctx.command, error)
    if refused:
        logger.info(f"command.refused | command={ctx.command} reason={type(error).__name__}", extra={"event": "command.refused"})
    else:
        cause = getattr(error, "original", error)
        logger.error(f"command.failed | command={ctx.command} error={type(cause).__name__}: {cause}", exc_info=cause, extra={"event": "command.failed"})
    try:
        await safe_send(ctx, refused or FAILED, delete_after=SHOWN_S)
    except discord.HTTPException as exc:
        logger.warning(f"command.answer_failed | command={ctx.command} error={exc}", extra={"event": "command.answer_failed"})
