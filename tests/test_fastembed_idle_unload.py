"""Idle-TTL unload for fastembed ONNX sessions. [PA][REH]"""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import closing

import numpy as np
import pytest

from bot.rag.fastembed_embedding import FastEmbedEmbedding, unload_idle_models


class FakeModel:
    def embed(self, texts):
        return [np.ones(384, dtype=np.float32) for _ in texts]


@pytest.fixture
def embedder():
    inst = FastEmbedEmbedding()
    inst.model = object()  # simulate a loaded session without the real model
    inst.embedding_dim = 384
    return inst


class TestUnloadIdleModels:
    def test_unloads_after_ttl(self, embedder) -> None:
        embedder._last_used = time.monotonic() - 1000
        assert unload_idle_models(900) >= 1
        assert embedder.model is None

    def test_keeps_recently_used(self, embedder) -> None:
        embedder._last_used = time.monotonic()
        unload_idle_models(900)
        assert embedder.model is not None

    def test_disabled_ttl_is_noop(self, embedder) -> None:
        embedder._last_used = time.monotonic() - 1000
        assert unload_idle_models(0) == 0
        assert embedder.model is not None

    async def test_encode_reloads_after_unload(self, embedder, monkeypatch) -> None:
        """After an idle unload, the next encode lazily reloads. [REH]"""
        embedder._last_used = time.monotonic() - 1000
        unload_idle_models(900)
        assert embedder.model is None

        def fake_load():
            embedder.model = FakeModel()
            embedder.embedding_dim = 384

        monkeypatch.setattr(embedder, "_load_sync", fake_load)

        result = await embedder.encode(["hello"])
        assert result.shape == (1, 384)
        assert embedder.model is not None


def test_load_outlives_the_event_loop_that_asked_for_it(embedder, monkeypatch) -> None:
    """The next caller waits for the load already running and shares it. It used to wait for ever. [REH]"""
    embedder.model = None
    started, finish, loads = threading.Event(), threading.Event(), []

    def slow_load() -> None:
        loads.append(1)
        started.set()
        finish.wait(5)
        embedder.model = FakeModel()

    async def ask_and_leave() -> asyncio.Task:
        task = asyncio.create_task(embedder.encode(["first"]))
        await asyncio.to_thread(started.wait, 5)
        return task

    monkeypatch.setattr(embedder, "_load_sync", slow_load)
    with closing(asyncio.new_event_loop()) as loop:
        cut_off = loop.run_until_complete(ask_and_leave())

    threading.Timer(0.1, finish.set).start()
    with closing(asyncio.new_event_loop()) as loop:
        result = loop.run_until_complete(asyncio.wait_for(embedder.encode(["second"]), 3))

    assert result.shape == (1, 384)
    assert loads == [1]
    assert not cut_off.done()
