"""Typing indicator stops the moment a message is sent, even inside a still-open typing() block. [REH]"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from discord import context_managers, http

from bot.core import typing_guard

PING_INTERVAL_S = 0.01


class _FakeHTTP(http.HTTPClient):
    """Real HTTPClient methods; only the network layer is faked."""

    def __init__(self, events: list[tuple[str, int]]) -> None:  # noqa: D107 - skip real __init__
        self.events = events

    async def send_typing(self, channel_id):  # type: ignore[override]
        self.events.append(("typing", int(channel_id)))

    def request(self, route, **kwargs):  # type: ignore[override]
        async def _post():
            self.events.append(("message", int(route.channel_id)))
            return {"id": "1"}

        return _post()


def _messageable(http_client: _FakeHTTP, channel_id: int):
    state = SimpleNamespace(loop=asyncio.get_running_loop(), http=http_client)
    channel = SimpleNamespace(id=channel_id, _state=state)

    async def _get_channel():
        return channel

    return SimpleNamespace(_state=state, _get_channel=_get_channel)


async def _fast_sleep(_delay):
    await _REAL_SLEEP(PING_INTERVAL_S)


_REAL_SLEEP = asyncio.sleep


async def test_no_typing_ping_after_message_sent(monkeypatch):
    typing_guard.install()
    monkeypatch.setattr(context_managers.asyncio, "sleep", _fast_sleep)
    events: list[tuple[str, int]] = []
    client = _FakeHTTP(events)

    async with context_managers.Typing(_messageable(client, 42)):
        await _REAL_SLEEP(PING_INTERVAL_S * 5)  # "generating": loop pings
        assert typing_guard.active_count(42) == 1
        await client.send_message(42, params=SimpleNamespace(multipart=None, payload={}, files=None))
        await _REAL_SLEEP(PING_INTERVAL_S * 10)  # post-send work while the block is still open

    sent_at = events.index(("message", 42))
    assert events.count(("typing", 42)) >= 2
    assert ("typing", 42) not in events[sent_at + 1 :]
    assert typing_guard.active_count(42) == 0


async def test_send_only_stops_typing_in_that_channel(monkeypatch):
    typing_guard.install()
    monkeypatch.setattr(context_managers.asyncio, "sleep", _fast_sleep)
    events: list[tuple[str, int]] = []
    client = _FakeHTTP(events)

    async with context_managers.Typing(_messageable(client, 7)):
        await client.send_message(8, params=SimpleNamespace(multipart=None, payload={}, files=None))
        assert typing_guard.active_count(7) == 1
        await _REAL_SLEEP(PING_INTERVAL_S * 5)
    assert events.count(("typing", 7)) >= 2


async def test_stop_typing_without_loops_is_noop():
    assert await typing_guard.stop_typing(999) == 0


def test_install_is_idempotent():
    typing_guard.install()
    first = http.HTTPClient.send_message
    typing_guard.install()
    assert http.HTTPClient.send_message is first


class _SlowHTTP(_FakeHTTP):
    """First typing ping hangs like a POST on a lossy WAN link."""

    async def send_typing(self, channel_id):  # type: ignore[override]
        await _REAL_SLEEP(30)
        self.events.append(("typing", int(channel_id)))


async def test_enter_does_not_wait_for_slow_first_ping(monkeypatch):
    typing_guard.install()
    monkeypatch.setattr(context_managers.asyncio, "sleep", _fast_sleep)
    events: list[tuple[str, int]] = []
    client = _SlowHTTP(events)
    loop = asyncio.get_running_loop()

    start = loop.time()
    async with context_managers.Typing(_messageable(client, 5)):
        assert loop.time() - start < 0.5  # reply work starts at once
        await client.send_message(5, params=SimpleNamespace(multipart=None, payload={}, files=None))
    assert events == [("message", 5)]  # in-flight ping cancelled, never lands after the message
    assert typing_guard.active_count(5) == 0


async def test_send_immediately_after_enter_leaves_no_ping(monkeypatch):
    typing_guard.install()
    monkeypatch.setattr(context_managers.asyncio, "sleep", _fast_sleep)
    events: list[tuple[str, int]] = []
    client = _FakeHTTP(events)

    async with context_managers.Typing(_messageable(client, 6)):
        await client.send_message(6, params=SimpleNamespace(multipart=None, payload={}, files=None))
        await _REAL_SLEEP(PING_INTERVAL_S * 10)
    sent_at = events.index(("message", 6))
    assert ("typing", 6) not in events[sent_at + 1 :]
