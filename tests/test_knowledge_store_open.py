"""Opening the knowledge store takes seconds. The bot goes on meanwhile. [PA]"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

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


def _store(tmp_path) -> ChromaRAGBackend:
    return ChromaRAGBackend(db_path=str(tmp_path), collection_name="test", embedding_model=SimpleNamespace(encode=None, encode_single=None))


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

    def _open(self) -> None:
        tries.append(1)
        if len(tries) == 1:
            raise OSError("disk is busy")
        self._initialized = True

    monkeypatch.setattr(ChromaRAGBackend, "_open", _open)
    store = _store(tmp_path)
    with pytest.raises(OSError, match="busy"):
        await store.initialize()
    await store.initialize()
    assert len(tries) == 2
