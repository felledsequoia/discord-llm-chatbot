"""What the health check does when the bot takes much memory."""

from __future__ import annotations

import gc
from types import SimpleNamespace

import pytest

import bot.tasks as tasks


@pytest.mark.parametrize(("before", "after", "saved"), [(1500, 1300, 200.0), (1500, 1510, 0.0)])
def test_reclaiming_memory_says_how_much_it_saved(monkeypatch, before, after, saved) -> None:
    sizes = iter((before, after))
    done = []
    monkeypatch.setattr("psutil.Process", lambda: SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=next(sizes) * 1024 * 1024)))
    monkeypatch.setattr(gc, "collect", lambda: done.append("collected"))
    monkeypatch.setattr(tasks, "_malloc_trim", lambda: done.append("handed back"))

    assert tasks._reclaim_memory() == saved
    assert done == ["collected", "handed back"]
