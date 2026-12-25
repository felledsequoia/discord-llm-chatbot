"""Opening the memory search takes 2 to 5 s. Nobody should wait for it, least of all the whole bot. [PA]"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from bot.memory import service as memory_service
from bot.memory.semantic_store import CuratedMemorySemanticStore
from bot.rag.chroma_backend import ChromaRAGBackend


@pytest.fixture
def opened(monkeypatch):
    """Threads in which a (slow) store was opened."""
    threads = []

    def _open(self) -> None:
        time.sleep(0.2)
        threads.append(threading.current_thread())
        self._initialized = True

    monkeypatch.setattr(ChromaRAGBackend, "_open", _open)
    return threads


def _store(tmp_path) -> CuratedMemorySemanticStore:
    return CuratedMemorySemanticStore(db_path=str(tmp_path), collection_name="test", embedding_model=SimpleNamespace(encode=None, encode_single=None))


async def test_the_bot_goes_on_while_the_store_opens(tmp_path, opened):
    opening = asyncio.create_task(_store(tmp_path).initialize())
    beats = 0
    while not opening.done():
        await asyncio.sleep(0.01)
        beats += 1
    await opening
    assert beats >= 5
    assert threading.main_thread() not in opened


async def test_two_replies_at_once_open_it_once(tmp_path, opened):
    store = _store(tmp_path)
    await asyncio.gather(store.initialize(), store.initialize(), store.initialize())
    await store.initialize()
    assert len(opened) == 1


async def test_a_reply_that_gives_up_does_not_make_the_next_one_open_it_again(tmp_path, opened):
    store = _store(tmp_path)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(store.initialize(), timeout=0.05)
    await store.initialize()
    assert len(opened) == 1


async def test_a_store_that_would_not_open_is_tried_again(tmp_path, monkeypatch):
    tries = []

    def _open(_self) -> None:
        tries.append(1)
        if len(tries) == 1:
            raise OSError("disk is busy")

    monkeypatch.setattr(ChromaRAGBackend, "_open", _open)
    store = _store(tmp_path)
    with pytest.raises(OSError, match="busy"):
        await store.initialize()
    await store.initialize()
    assert len(tries) == 2


# --- at the start of the bot --------------------------------------------------------------------


class _Bot:
    def __init__(self) -> None:
        self.online = asyncio.Event()

    async def wait_until_ready(self) -> None:
        await self.online.wait()


def _service(monkeypatch, *, enabled=True, error=None):
    opens = []

    async def _initialize() -> None:
        opens.append(1)
        if error:
            raise error

    service = SimpleNamespace(enabled=enabled, semantic_store=SimpleNamespace(initialize=_initialize))

    async def _get(_bot=None):
        return service

    monkeypatch.setattr(memory_service, "get_memory_service", _get)
    return opens


async def test_it_is_opened_after_the_login_not_before(monkeypatch):
    opens, bot = _service(monkeypatch), _Bot()
    task = asyncio.create_task(memory_service.open_memory_search(bot))
    await asyncio.sleep(0.01)
    assert not opens
    bot.online.set()
    await task
    assert opens == [1]


async def test_a_switched_off_memory_stays_closed(monkeypatch):
    opens, bot = _service(monkeypatch, enabled=False), _Bot()
    bot.online.set()
    await memory_service.open_memory_search(bot)
    assert not opens


async def test_a_failure_is_only_reported(monkeypatch, caplog):
    opens, bot = _service(monkeypatch, error=RuntimeError("no such model")), _Bot()
    bot.online.set()
    with caplog.at_level("WARNING"):
        await memory_service.open_memory_search(bot)
    assert opens == [1]
    assert "no such model" in caplog.text
