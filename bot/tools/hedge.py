"""Ask more models while the first is silent, and use the first reply. [PA][REH]"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from bot.utils.logging import get_logger

logger = get_logger(__name__)

# asyncio keeps only weak references to tasks, so a call nobody waits for is held here. [RM]
_unwatched: set[asyncio.Task[Any]] = set()


async def first_reply(ask: Callable[[str], Awaitable[Any]], model: str, rivals: Iterable[str], after_s: float) -> tuple[str, Any] | None:
    """(model, reply) of whichever model replies first; None when every call failed.

    ``ask(name)`` returns that model's reply, or None when its call failed, and must
    end by itself. The next of ``rivals`` is asked each time ``after_s`` passes without
    a reply, and at once when one call fails while another is still silent.
    """
    waiting = list(rivals)
    calls = {asyncio.create_task(ask(model)): model}
    try:
        while calls:
            done, _ = await asyncio.wait(calls, timeout=after_s if waiting else None, return_when=asyncio.FIRST_COMPLETED)
            for call in done:
                name = calls.pop(call)
                if call.result() is None:
                    continue
                if name != model:
                    logger.info("tools.hedge_won model=%s", name)
                    _let_finish(calls)
                return name, call.result()
            if calls and waiting:
                rival = waiting.pop(0)
                logger.info("tools.hedge silent=%s after_s=%.1f asking=%s", ",".join(calls.values()), after_s, rival)
                calls[asyncio.create_task(ask(rival))] = rival
        return None
    finally:
        for call in calls:
            call.cancel()


def _let_finish(calls: dict[asyncio.Task[Any], str]) -> None:
    """Leave the silent calls running unwatched, so ``ask`` still learns which models hung. [REH]"""
    for call in list(calls):
        del calls[call]
        _unwatched.add(call)
        call.add_done_callback(_unwatched.discard)
