"""Stop the typing indicator the moment a message is sent. [REH][RM]

discord.py's ``channel.typing()`` context starts a background task that POSTs
``/typing`` every 5s until the ``async with`` block exits. Our handlers keep
those blocks open past the send (the per-user processor wraps the whole
``_process_single_message``, including post-send work; the router and the
dispatcher open their own blocks too). Any ping that fires after the message
is created re-shows "is typing..." for ~10s, so users saw the indicator stop
at send and then start again.

Fix at the library boundary, so every send path is covered (raw ``.send`` /
``.reply`` / chunked / ``safe_send``): every typing task is registered per
channel, and ``HTTPClient.send_message`` cancels and awaits that channel's
typing tasks BEFORE posting the message. Cancelled pings are therefore
ordered before the message, and Discord clears the indicator on message
create. The ``async with`` blocks still exit normally (cancel is idempotent).

Entering never blocks: stock ``Typing.__aenter__`` awaits the first ``/typing``
POST before returning, so on a slow link (live 2026-12-14: WAN packet loss,
20s stall) every ``async with typing()`` held the actual reply hostage to a
cosmetic indicator. The first ping now runs inside the background task.
"""

from __future__ import annotations

import asyncio
import functools
from contextlib import suppress
from typing import Any

from discord import context_managers, http

from bot.utils.logging import get_logger

logger = get_logger(__name__)

# Upper bound on waiting for an in-flight typing ping to unwind. [PA]
_CANCEL_WAIT_S = 2.0

_tasks: dict[int, set[asyncio.Task]] = {}
_installed = False


def _channel_key(channel_id: Any) -> int | None:
    try:
        return int(channel_id)
    except (TypeError, ValueError):
        return None


def register(channel_id: Any, task: asyncio.Task) -> None:
    key = _channel_key(channel_id)
    if key is None:
        return
    bucket = _tasks.setdefault(key, set())
    bucket.add(task)
    task.add_done_callback(functools.partial(_discard, key))


def _discard(key: int, task: asyncio.Task) -> None:
    bucket = _tasks.get(key)
    if bucket is None:
        return
    bucket.discard(task)
    if not bucket:
        _tasks.pop(key, None)


def active_count(channel_id: Any) -> int:
    key = _channel_key(channel_id)
    return len(_tasks.get(key, ())) if key is not None else 0


async def stop_typing(channel_id: Any) -> int:
    """Cancel every typing loop for this channel and wait for them to unwind."""
    key = _channel_key(channel_id)
    live = [t for t in _tasks.get(key, ()) if not t.done()] if key is not None else []
    if not live:
        return 0
    for task in live:
        task.cancel()
    with suppress(Exception):
        await asyncio.wait(live, timeout=_CANCEL_WAIT_S)
    logger.debug("typing.stopped_on_send channel=%s loops=%d", key, len(live))
    return len(live)


def install() -> None:
    """Patch discord.py once: register typing loops, stop them before each send."""
    global _installed
    if _installed:
        return

    original_aenter = context_managers.Typing.__aenter__
    original_send = http.HTTPClient.send_message

    async def _typing_loop(self: context_managers.Typing) -> None:
        channel = await self._get_channel()
        register(getattr(channel, "id", None), asyncio.current_task())
        try:
            await channel._state.http.send_typing(channel.id)
        except Exception as exc:  # noqa: BLE001 - cosmetic; never break the reply
            logger.debug("typing.first_ping_failed channel=%s error=%s", getattr(channel, "id", None), exc)
            return
        await self.do_typing()

    @functools.wraps(original_aenter)
    async def __aenter__(self: context_managers.Typing) -> None:
        # Return at once; first ping + 5s loop run in the background. [PA][REH]
        self.task = self.loop.create_task(_typing_loop(self))
        self.task.add_done_callback(context_managers._typing_done_callback)

    @functools.wraps(original_send)
    async def send_message(self: http.HTTPClient, channel_id: Any, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0)  # let just-entered typing tasks start and register
        await stop_typing(channel_id)
        return await original_send(self, channel_id, *args, **kwargs)

    setattr(context_managers.Typing, "__aenter__", __aenter__)  # noqa: B010
    setattr(http.HTTPClient, "send_message", send_message)  # noqa: B010
    _installed = True
    logger.info("typing_guard.installed | typing stops when a message is sent")
