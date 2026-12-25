"""Ask a person before something that cannot be undone. [REH]"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .output import safe_edit, safe_send

if TYPE_CHECKING:
    import discord
    from discord.ext import commands

CONFIRM_WAIT_S = 30.0

_taken: set[int] = set()


async def confirmed(ctx: commands.Context, question: str) -> bool:
    """Ask, and wait for a "yes" from the same person in the same chat."""
    asked = await safe_send(ctx, f"⚠️ {question} This cannot be undone. Type `yes` to confirm.")

    def is_yes(message: discord.Message) -> bool:
        if message.author != ctx.author or message.channel != ctx.channel or message.content.strip().lower() != "yes":
            return False
        _taken.add(message.id)
        return True

    try:
        await ctx.bot.wait_for("message", check=is_yes, timeout=CONFIRM_WAIT_S)
    except TimeoutError:
        await safe_edit(asked, content="Cancelled, because no `yes` came in time.")
        return False
    return True


def was_a_yes(message: discord.Message) -> bool:
    """True for a "yes" that a command was waiting for: the model must not answer it too.

    discord.py runs the check in ``confirmed`` before it calls ``on_message``.
    """
    if message.id not in _taken:
        return False
    _taken.discard(message.id)
    return True
