"""!watch hands its options to the transcriber in the right places. [REH]"""

from __future__ import annotations

from contextlib import asynccontextmanager
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import bot.commands.video_commands as video_module
from bot.commands.video_commands import VideoCommands
from bot.hear import hear_infer_from_url

URL = "https://youtu.be/dQw4w9WgXcQ"


@asynccontextmanager
async def _typing():
    yield


@pytest.mark.parametrize(("options", "force_refresh"), [("", False), ("--force", True), ("--speed 2.0", False)])
async def test_watch_reads_the_cache_unless_forced(monkeypatch, options: str, force_refresh: bool) -> None:
    metadata = {
        "title": "Some Video",
        "url": URL,
        "source": "youtube",
        "uploader": "Somebody",
        "original_duration_s": 10.0,
        "processed_duration_s": 8.0,
        "speedup_factor": 1.25,
        "cache_hit": False,
        "timestamp": "2026-12-25T00:00:00+00:00",
    }
    transcribe = AsyncMock(return_value={"transcription": "hello there", "metadata": metadata})
    edit = AsyncMock()
    monkeypatch.setattr(video_module, "hear_infer_from_url", transcribe)
    monkeypatch.setattr(video_module, "safe_edit", edit)
    ctx = SimpleNamespace(reply=AsyncMock(), typing=_typing, author=SimpleNamespace(id=1), guild=None)
    cog = VideoCommands(SimpleNamespace())

    await cog.watch_video.callback(cog, ctx, URL, options=options)

    # Bind to the real signature: a mock takes arguments in any order, the real one does not.
    call = inspect.signature(hear_infer_from_url).bind(*transcribe.await_args.args, **transcribe.await_args.kwargs).arguments
    assert call == {"url": URL, "force_refresh": force_refresh}
    assert "hello there" in edit.await_args.kwargs["embed"].fields[1].value
