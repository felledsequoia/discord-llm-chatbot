"""Tool: search this server's message archive.
[CA][SFT][IV][PA].

Answers "what did dre say about the knicks last week" from the SQLite server
archive (full-text indexed), not just the last N messages.

Privacy: the archive holds every channel the bot can read. A result is kept only
if the asker, and everyone who can read along where they ask, may read it in its
own channel too. Results are mention-sanitised and wrapped as untrusted.
"""

from __future__ import annotations

import re
from functools import cache
from itertools import islice
from typing import TYPE_CHECKING, Any

import discord

from bot.utils.logging import get_logger

from ..types import ToolContext, ToolResult, ToolSpec
from .history import MAX_CHARS_PER_MESSAGE, _sanitize

if TYPE_CHECKING:
    from collections.abc import Callable

logger = get_logger(__name__)

DEFAULT_RESULTS = 5
MAX_RESULTS = 8
# More than are shown: some are the bot's own or from channels that may not be quoted here. [CMV]
FETCH_LIMIT = 50
MAX_QUERY_CHARS = 200
MAX_AUTHOR_CHARS = 64
_USER_ID_RE = re.compile(r"<@!?(\d{15,21})>|(\d{15,21})")

DESCRIPTION = (
    "Search this Discord server's past messages by keywords, optionally only from one person. "
    "Use for questions about what someone said, when something was discussed, or finding an old link or take "
    "-- anything older than the recent scrollback. Returns dated messages with author and channel."
)

PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "Keywords to find, e.g. 'knicks trade'. Not a full sentence."},
        "author": {"type": "string", "description": "Optional: name or username of the person who said it."},
        "max_results": {"type": "integer", "minimum": 1, "maximum": MAX_RESULTS, "default": DEFAULT_RESULTS},
    },
    "required": ["query"],
}


def _may_read(channel: Any, who: Any) -> bool:
    perms = channel.permissions_for(who)
    return bool(perms.view_channel and perms.read_message_history)


def _readers(channel: Any, guild: Any) -> set[int]:
    """The roles that may read ``channel``. A bot's own role is nobody reading along."""
    return {role.id for role in guild.roles if not role.is_bot_managed() and _may_read(channel, role)}


def _place_filter(message: Any) -> Callable[[str], bool]:
    """Tells if a channel or thread may be quoted in the answer to ``message``. [SFT]

    The asker must be able to read it, and so must everyone who reads the answer: a moderator who asks in the main
    channel must not make the bot repeat staff talk there.
    """
    guild, asked_in = message.guild, message.channel
    present = _readers(asked_in, guild)

    @cache
    def may_quote(channel_id: str) -> bool:
        channel = guild.get_channel_or_thread(int(channel_id))
        if channel is None or not _may_read(channel, message.author):
            return False
        if channel.id == asked_in.id:
            return True
        if isinstance(channel, discord.Thread) and channel.is_private():  # its permissions are those of the channel around it
            return False
        return present <= _readers(channel, guild)

    return may_quote


def _render(results: list[Any]) -> str:
    lines = []
    for r in results:
        date = (r.created_at or "")[:10]
        where = f"#{r.channel_name}" if r.channel_name else "a channel"
        text = r.clean_content if len(r.clean_content) <= MAX_CHARS_PER_MESSAGE else r.snippet
        lines.append(f"- [{date}] {_sanitize(r.author_name or 'someone')} in {where}: {_sanitize(text)}")
    return "\n".join(lines)


async def search_chat_history(ctx: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    """Full-text search of the server archive, filtered to what may be quoted where the question was asked."""
    message = ctx.message
    guild = getattr(message, "guild", None)
    if guild is None:
        return ToolResult.failure("chat history search only works inside a server")
    query = " ".join(str(arguments.get("query") or "").split())[:MAX_QUERY_CHARS]
    if not query:
        return ToolResult.failure("query is required")
    author = " ".join(str(arguments.get("author") or "").split())[:MAX_AUTHOR_CHARS] or None
    # The model often passes a ping (<@123>) or bare ID instead of a name. [IV]
    mention = _USER_ID_RE.fullmatch(author or "")
    author_id = (mention.group(1) or mention.group(2)) if mention else None
    try:
        limit = max(1, min(MAX_RESULTS, int(arguments.get("max_results") or DEFAULT_RESULTS)))
    except (TypeError, ValueError):
        limit = DEFAULT_RESULTS

    from bot.server_archive import search_archive

    # The bot's earlier answers repeat the words of the question; only show them when asked for.
    bot_id = None if author else str(guild.me.id)
    may_quote = _place_filter(message)

    async def search(*, any_word: bool) -> list[Any]:
        found = await search_archive(
            query,
            guild_id=str(guild.id),
            author_id=author_id,
            author_name=None if author_id else author,
            limit=FETCH_LIMIT,
            any_word=any_word,
        )
        others = (r for r in found if r.message_id != str(message.id) and r.author_id != bot_id)
        return list(islice((r for r in others if may_quote(r.thread_id or r.channel_id)), limit))

    exact = await search(any_word=False)
    # Chat messages are short: few hold every word asked for. The question itself does, so this looks at what is left.
    shown = exact or await search(any_word=True)
    logger.info("tool.search_chat_history query=%s author=%s exact=%d shown=%d", query[:60], author, len(exact), len(shown))
    if not shown:
        who = " from that person" if author_id else (f" from {author}" if author else "")
        return ToolResult.success(f'No messages{who} matching "{query}". Try fewer or different keywords.')

    note = "" if exact else "No message has all of these words. The closest ones:\n"
    return ToolResult.untrusted(note + _render(shown), "server chat archive")


SPEC = ToolSpec(
    name="search_chat_history",
    description=DESCRIPTION,
    parameters=PARAMETERS,
    handler=search_chat_history,
    timeout_s=15.0,
)
