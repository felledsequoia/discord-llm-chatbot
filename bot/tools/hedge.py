"""Ask a second model when the first is slow, and use the first reply. [PA][REH]"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from bot.utils.logging import get_logger

logger = get_logger(__name__)

# asyncio keeps only weak references to tasks, so a call nobody waits for is held here. [RM]
_unwatched: set[asyncio.Task[Any]] = set()


async def first_reply(ask: Callable[[str], Awaitable[Any]], model: str, rival: str | None, after_s: float) -> tuple[str, Any] | None:
    """(model, reply) of whichever model replies first; None when every call failed.

    ``ask(name)`` returns that model's reply, or None when its call failed, and must
    end by itself. ``rival`` is asked only when ``model`` is still silent after
    ``after_s``.
    """
    calls = {asyncio.create_task(ask(model)): model}
    try:
        if rival and not (await asyncio.wait(calls, timeout=after_s))[0]:
            logger.info("tools.hedge slow=%s after_s=%.1f asking=%s", model, after_s, rival)
            calls[asyncio.create_task(ask(rival))] = rival
        while calls:
            done, _ = await asyncio.wait(calls, return_when=asyncio.FIRST_COMPLETED)
            for call in done:
                name = calls.pop(call)
                if call.result() is None:
                    continue
                if name == rival:
                    logger.info("tools.hedge_won model=%s", rival)
                    _let_finish(calls)
                return name, call.result()
        return None
    finally:
        for call in calls:
            call.cancel()


def _let_finish(calls: dict[asyncio.Task[Any], str]) -> None:
    """Leave the slow call running unwatched, so ``ask`` still learns whether the model hung. [REH]"""
    for call in list(calls):
        del calls[call]
        _unwatched.add(call)
        call.add_done_callback(_unwatched.discard)
