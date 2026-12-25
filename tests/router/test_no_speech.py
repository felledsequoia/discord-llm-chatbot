"""A clip nobody speaks in is told apart from a transcription that failed. [REH]"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.exceptions import InferenceError, NoAudioStreamError
from bot.modality import InputItem
from bot.router import Router

NOBODY_SPEAKS = {"transcription": "", "metadata": {"media_url": "https://example.org/en.mp4"}}


@pytest.fixture
def router() -> Router:
    return Router(SimpleNamespace(config={}, user=SimpleNamespace(id=1), tts_manager=None, loop=None, system_prompts={}))


@pytest.mark.parametrize(
    ("heard", "told"),
    [
        ({"return_value": ""}, "No speech was made out in clip.mp4"),
        ({"side_effect": NoAudioStreamError("No audio stream")}, "clip.mp4 has no sound"),
        ({"side_effect": InferenceError("model did not load")}, "temporarily unavailable"),
    ],
)
async def test_the_model_is_told_why_an_upload_has_no_words(router, monkeypatch, heard, told) -> None:
    """Music without words used to read "temporarily unavailable, please try again"."""
    brain = AsyncMock()
    monkeypatch.setattr("bot.router.brain_infer", brain)
    monkeypatch.setattr("bot.router.hear_infer", AsyncMock(**heard))
    clip = SimpleNamespace(filename="clip.mp4", content_type="video/mp4", size=10, save=AsyncMock())
    await router._flow_process_attachments_multimodal(MagicMock(id=1, attachments=[clip], content="what is this"))
    prompt = brain.await_args.args[0]
    assert told in prompt and "what is this" in prompt


async def test_a_video_file_without_speech_is_told_by_what_it_shows(router, monkeypatch) -> None:
    monkeypatch.setattr("bot.router.hear_infer_from_url", AsyncMock(return_value=NOBODY_SPEAKS))
    monkeypatch.setattr("bot.video_frame.describe_video_still", AsyncMock(return_value="a cat"))
    answer = await router._handle_video_file_url("https://example.org/en.mp4", SimpleNamespace(content_type="video/mp4", filename="en.mp4"), MagicMock(id=1))
    assert "No speech was made out in en.mp4" in answer and "a cat" in answer


async def test_an_audio_file_without_speech_gets_an_answer(router, monkeypatch) -> None:
    monkeypatch.setattr("bot.router.hear_infer_from_url", AsyncMock(return_value=NOBODY_SPEAKS))
    answer = await router._handle_audio_url("https://example.org/song.mp3", SimpleNamespace(content_type="audio/mpeg", filename="song.mp3"))
    assert "No speech was made out in song.mp3" in answer


@pytest.mark.parametrize("page", ["the words of the page", None])
async def test_a_video_page_without_speech_is_answered_from_the_page(router, monkeypatch, page) -> None:
    url = "https://example.org/watch/1"
    monkeypatch.setattr("bot.router.hear_infer_from_url", AsyncMock(return_value=NOBODY_SPEAKS))
    monkeypatch.setattr(router, "_recover_video_url_as_article", AsyncMock(return_value=page))
    assert (page or f"No speech was made out in {url}") in await router._handle_video_url(InputItem("url", url, 0))
