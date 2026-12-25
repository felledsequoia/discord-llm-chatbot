"""Keep answers that cost a lot, and let callers who want the same one at the same time share the work. [PA]"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Hashable


class SingleFlightCache:
    """At most ``max_entries`` answers, each for ``ttl_s`` seconds. An error is never kept: the next caller tries again."""

    def __init__(self, ttl_s: float, max_entries: int = 2000) -> None:
        self._ttl_s = ttl_s
        self._max_entries = max_entries
        self._kept: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()  # oldest use first
        self._running: dict[Hashable, asyncio.Task[Any]] = {}

    async def get_or_compute(self, key: Hashable, compute: Callable[[], Awaitable[Any]]) -> tuple[Any, bool]:
        """The answer, and True when this call did not have to work for it."""
        expires, answer = self._kept.get(key, (0.0, None))
        if time.monotonic() < expires:
            self._kept.move_to_end(key)
            return answer, True
        task = self._running.get(key)
        shared = task is not None
        if task is None:
            task = self._running[key] = asyncio.create_task(self._compute(key, compute))
        # Shielded: a caller who gives up must not take the answer away from the others. [REH]
        return await asyncio.shield(task), shared

    async def _compute(self, key: Hashable, compute: Callable[[], Awaitable[Any]]) -> Any:
        try:
            answer = await compute()
        finally:
            del self._running[key]
        self._kept[key] = (time.monotonic() + self._ttl_s, answer)
        self._kept.move_to_end(key)
        while len(self._kept) > self._max_entries:
            self._kept.popitem(last=False)
        return answer
