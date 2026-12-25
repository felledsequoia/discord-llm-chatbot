"""Wait in a test for the thing that should happen, not for a fixed time."""

import asyncio
from collections.abc import Callable
from typing import Any


async def until(condition: Callable[[], Any], within_s: float = 2.0) -> None:
    """Let other tasks run until ``condition()`` holds, for at most ``within_s``. The caller asserts."""
    for _ in range(int(within_s / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
