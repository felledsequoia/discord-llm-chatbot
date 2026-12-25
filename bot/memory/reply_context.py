"""What the bot knows when it writes a reply: the chat so far and the asker's saved memories. [CA]

Shared by the tool loop and the ordinary text flow, so neither path can quietly answer
with less than the other.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import discord

from bot.utils.logging import get_logger

from .service import build_memory_prompt_block

logger = get_logger(__name__)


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


async def saved_memories(message: discord.Message | None, query: str, cfg: Mapping[str, Any]) -> str:
    """The asker's saved memories as a prompt block, or "" when there are none or they can't be read. [REH]"""
    if message is None or not cfg.get("PERSISTENT_MEMORY_ENABLE", True):
        return ""
    guild, channel = getattr(message, "guild", None), getattr(message, "channel", None)
    try:
        return await build_memory_prompt_block(
            user_id=str(message.author.id),
            guild_id=str(guild.id) if guild else None,
            channel_id=str(channel.id) if channel else None,
            thread_id=str(channel.id) if isinstance(channel, discord.Thread) else None,
            query=query,
            max_chars=int(cfg.get("PERSISTENT_MEMORY_MAX_PROMPT_CHARS", 1200)),
            top_k=int(cfg.get("PERSISTENT_MEMORY_TOP_K", 6)),
        )
    except Exception as exc:  # noqa: BLE001 - a reply without memories beats no reply [REH]
        logger.warning("memory.prompt_block_failed error=%s", exc, extra={"subsys": "memory", "event": "memory.prompt_block_failed"})
        return ""
