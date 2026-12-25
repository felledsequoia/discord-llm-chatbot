"""What the bot knows when it writes a reply: the chat so far, and what is saved about the asker and the server. [CA]

Shared by the tool loop and the ordinary text flow, so neither path can quietly answer
with less than the other.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import discord

from bot.utils.logging import get_logger

from .profiles import server_memories
from .service import build_memory_prompt_block

logger = get_logger(__name__)

SERVER_BLOCK_HEADER = "What the admins of this server want you to know about it. Use it when it fits:"


def chat_so_far(message: discord.Message | None, bot: Any, local_block: str = "", *, ambient: bool = False) -> str:
    """``local_block`` (reply chain, thread, ambient) alone when there is one, else the rolling chat history.

    An ambient reply never gets the history: an old, unrelated exchange would hijack it.
    """
    store = getattr(bot, "enhanced_context_manager", None)
    if local_block or ambient or message is None or not store:
        return local_block
    if os.getenv("USE_ENHANCED_CONTEXT", "true").lower() != "true":
        return local_block
    return store.history_before(message)


def about_server(guild: discord.Guild | None, max_chars: int) -> str:
    """What admins saved with `!server-memory add`: newest first, cut at ``max_chars``. "" when there is nothing."""
    lines = "\n".join(f"- {memory['content']}" for memory in reversed(server_memories(guild.id))) if guild else ""
    return f"{SERVER_BLOCK_HEADER}\n{lines[:max_chars]}" if lines else ""


async def saved_memories(message: discord.Message | None, query: str, cfg: Mapping[str, Any]) -> str:
    """What is saved about this server and about the asker, as a prompt block. "" when nothing is, or it can't be read. [REH]"""
    if message is None or not cfg.get("PERSISTENT_MEMORY_ENABLE", True):
        return ""
    guild, channel = getattr(message, "guild", None), getattr(message, "channel", None)
    max_chars = int(cfg.get("PERSISTENT_MEMORY_MAX_PROMPT_CHARS", 1200))
    try:
        about_asker = await build_memory_prompt_block(
            user_id=str(message.author.id),
            guild_id=str(guild.id) if guild else None,
            channel_id=str(channel.id) if channel else None,
            thread_id=str(channel.id) if isinstance(channel, discord.Thread) else None,
            query=query,
            max_chars=max_chars,
            top_k=int(cfg.get("PERSISTENT_MEMORY_TOP_K", 6)),
        )
        return "\n\n".join(filter(None, (about_server(guild, max_chars), about_asker)))
    except Exception as exc:  # noqa: BLE001 - a reply without memories beats no reply [REH]
        logger.warning("memory.prompt_block_failed error=%s", exc, extra={"subsys": "memory", "event": "memory.prompt_block_failed"})
        return ""
