"""The bot must not stay offline while it looks for free models. [PA]"""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from bot.tasks import TaskManager
from bot.vision import free_model_discovery, free_text_discovery


@pytest.mark.parametrize(
    ("discovery", "start"),
    [(free_model_discovery, "_start_vision_discovery"), (free_text_discovery, "_start_text_discovery")],
)
async def test_startup_does_not_wait_for_model_discovery(monkeypatch, discovery, start: str) -> None:
    looking = asyncio.Event()

    async def slow_refresh() -> list[str]:
        looking.set()
        await asyncio.sleep(3600)
        return []

    monkeypatch.setattr(discovery, "is_enabled", lambda: True)
    monkeypatch.setattr(discovery, "refresh_and_apply", slow_refresh)
    try:
        await asyncio.wait_for(getattr(TaskManager(Mock()), start)(), timeout=1)
        await asyncio.wait_for(looking.wait(), timeout=1)
    finally:
        await discovery.stop_discovery_refresh()
