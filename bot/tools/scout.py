"""One small call that decides whether a message needs a lookup, while the persona already answers. [IV][PA]

With thinking off (REASONING_EFFORT=none) the persona's long prompt keeps the model
from using its tools: of 14 questions about prices, scores and news it looked up 1,
and made up the rest, source links included. The same model without the persona finds
the right lookup in under a second.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from datetime import datetime
from typing import Any

from bot.utils.logging import get_logger

from .registry import get_registry

logger = get_logger(__name__)

# All the scout may pick: nothing here posts, saves or spends. The persona still has
# every tool, and does call the others when a user asks for a picture or a voice note. [SFT]
LOOKUPS = frozenset(
    {
        "convert_currency",
        "get_price",
        "lookup_wikipedia",
        "read_channel_history",
        "read_webpage",
        "search_chat_history",
        "search_news",
        "view_image",
        "web_search",
    }
)

# The end of the conversation is enough to understand "what about eth". [PA]
MAX_CONTEXT_CHARS = 2000
MAX_TOKENS = 200

DIRECTIVE = """You check whether a chat message needs one of your tools before the bot answers it. Today is {today}.
Call the one tool that fits when:
- the answer depends on something that changes, or that may have changed since your training: prices, scores, schedules, opening hours, news, weather, what is out or new, who holds a job or title, what a person or company did. Results, scores, weather and opening hours: web_search.
- there is a link to read, or the message asks what was said, posted or missed in this server.
- the user tells the bot to look something up.
Search with the message's own words, plus the year {year} when it asks for the last, latest, new or current one. Never add a name, title or number that neither the message nor the conversation has: the newest one you remember is out of date.
Otherwise call no tool and answer only: no
That is for small talk, jokes, opinions, insults, how-tos, sums, translations and facts that never change, and for a request for a reminder, a picture or a voice note: the bot does those itself."""


async def scout(create: Callable[..., Awaitable[Any]], model: str, prompt: str, context: str | None, now: datetime, timeout_s: float) -> Any | None:
    """``model``'s response when it picks a lookup for ``prompt``, else None. Never raises. [REH]"""
    messages = [{"role": "system", "content": DIRECTIVE.format(today=f"{now:%A %d %B %Y}", year=now.year)}]
    if context:
        messages.append({"role": "system", "content": f"The conversation so far:\n{context[-MAX_CONTEXT_CHARS:]}"})
    messages.append({"role": "user", "content": prompt})
    tools = [t for t in get_registry().schemas() if t["function"]["name"] in LOOKUPS]
    request = {"model": model, "messages": messages, "tools": tools, "tool_choice": "auto", "max_tokens": MAX_TOKENS, "temperature": 0, "stream": False}
    try:
        response = await asyncio.wait_for(create(**request), timeout_s)
        names = [call.function.name for call in response.choices[0].message.tool_calls or []]
    except Exception as exc:  # noqa: BLE001 - the persona's own reply is already on its way [REH]
        logger.info("tools.scout_failed model=%s error=%s", model, str(exc) or type(exc).__name__)
        return None
    if not names or not LOOKUPS.issuperset(names):
        return None
    logger.info("tools.scout names=%s", names)
    return response


async def lookup_or_reply(lookup: Awaitable[Any | None], reply: Coroutine[Any, Any, Any | None]) -> Any | None:
    """``lookup``'s response when it picked a tool, else ``reply``'s. Both run at once. [PA]"""
    answering = asyncio.create_task(reply)
    try:
        return await lookup or await answering
    finally:
        answering.cancel()  # does nothing to a finished reply
