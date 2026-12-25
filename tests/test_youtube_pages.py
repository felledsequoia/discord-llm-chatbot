"""YouTube pages that are not one video: channels, playlists, posts, music links. [PA][REH]

They went to yt-dlp, which walked the whole listing for 26-50 s and found no transcript.
Read as plain pages they came back as the menu of languages on the cookie-consent page.
"""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import httpx
import pytest

import bot.router as router_module
from bot import web
from bot.exceptions import InferenceError
from bot.modality import InputItem, InputModality, _map_url_to_modality
from bot.router import Router

CHANNEL_URL = "https://www.youtube.com/@somebody"


def _page(title: str = "Some Channel", description: str = "I lift &amp; cook", listed: tuple[str, ...] = ()) -> str:
    videos = "".join(f'"lockupMetadataViewModel":{{"title":{{"content":"{t}"}}}},' for t in listed)
    return f'<meta property="og:title" content="{title}"><meta property="og:description" content="{description}"><script>{videos}</script>'


@pytest.mark.parametrize(
    "url",
    [
        CHANNEL_URL,
        "https://www.youtube.com/@somebody/videos",
        "https://www.youtube.com/channel/UC0123456789abcdefghijkl",
        "https://www.youtube.com/somebody",
        "https://youtube.com/playlist?list=PL123&si=abc",
        "http://youtube.com/post/Ugkx0123456",
        "https://m.youtube.com/results?search_query=cats",
        "https://music.youtube.com/playlist?list=PL123",
    ],
)
async def test_page_without_a_single_video_is_read_as_a_page(url: str) -> None:
    assert await _map_url_to_modality(url) == InputModality.GENERAL_URL


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123",
        "https://m.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://music.youtube.com/watch?v=dQw4w9WgXcQ&si=abc",
        "https://youtube.com/shorts/dQw4w9WgXcQ",
        "https://www.youtube.com/live/dQw4w9WgXcQ?si=abc",
        "https://www.youtube.com/embed/dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ",
    ],
)
async def test_single_video_still_gets_transcribed(url: str) -> None:
    assert await _map_url_to_modality(url) == InputModality.VIDEO_URL


def test_page_text_has_title_description_and_listed_videos() -> None:
    page = _page(listed=(r"First \"quoted\" video", r"Second \u00e9", r"Second \u00e9"))

    assert web._youtube_page_text(page, CHANNEL_URL).splitlines() == [
        "Some Channel",
        "I lift & cook",
        "Listed on this page:",
        '- First "quoted" video',
        "- Second \u00e9",
    ]


def test_page_text_skips_filler_caps_the_list_and_gives_up_without_a_title() -> None:
    page = _page(description=web._YT_STOCK_DESCRIPTION, listed=tuple(f"video {i}" for i in range(80)))
    lines = web._youtube_page_text(page, CHANNEL_URL).splitlines()

    assert lines[:3] == ["Some Channel", "Listed on this page:", "- video 0"]
    assert len(lines) == 2 + web.MAX_YT_LISTED_TITLES
    assert web._youtube_page_text("<html><p>no meta tags</p></html>", CHANNEL_URL) == ""


def test_recommendations_are_not_reported_as_part_of_a_video() -> None:
    page = _page(title="One Video", listed=("unrelated recommendation",))

    assert "unrelated" not in web._youtube_page_text(page, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")


@pytest.mark.parametrize(
    ("url", "sent"),
    [
        (CHANNEL_URL, True),
        ("https://music.youtube.com/watch?v=dQw4w9WgXcQ", True),
        ("https://example.com/", False),
        ("https://notyoutube.com/", False),
        ("https://youtube.com.evil.example/", False),
    ],
)
async def test_consent_answer_only_goes_to_youtube(url: str, sent: bool) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "text/html"}, text="<p>hi</p>")

    real_client = httpx.AsyncClient
    with (
        patch.object(web.httpx, "AsyncClient", lambda **kw: real_client(**kw, transport=httpx.MockTransport(answer))),
        patch("bot.url_safety.validate_url_with_dns", new=AsyncMock()),
    ):
        assert await web.fetch_url_content(url) is not None

    assert ("SOCS=CAI" in seen[0].headers.get("cookie", "")) is sent


@pytest.fixture
def router():
    bot = MagicMock(spec=discord.Client)
    bot.user = MagicMock(id=12345)
    bot.config = {}
    bot.tts_manager = bot.brain = bot.loop = AsyncMock()
    with (
        patch("bot.web.fetch_url_content", new=AsyncMock(return_value=(_page().encode(), "text/html; charset=utf-8"))),
        patch("bot.router.web_extractor", MagicMock(extract=AsyncMock())),
    ):
        yield Router(bot=bot, logger=MagicMock(spec=logging.Logger))


async def test_short_page_skips_the_slow_paywall_recovery(router: Router) -> None:
    with patch("bot.url_classifier.classify_url", new=AsyncMock(return_value=MagicMock(bucket=MagicMock(name="OTHER")))):
        result = await router._handle_general_url(InputItem(source_type="url", payload=CHANNEL_URL, order_index=0))

    assert "Some Channel\nI lift & cook" in result
    assert "UNVERIFIED EXTERNAL CONTENT" in result
    assert "Partial content" not in result
    router_module.web_extractor.extract.assert_not_awaited()


async def test_video_without_speech_is_answered_from_its_title_and_description(router: Router) -> None:
    silent = AsyncMock(side_effect=InferenceError("No speech detected"))
    with patch("bot.router.hear_infer_from_url", silent):
        result = await router._handle_video_url(InputItem("url", "https://www.youtube.com/watch?v=dQw4w9WgXcQ", 0))

    silent.assert_awaited_once()
    assert result.startswith("No transcript for this video.")
    assert "Some Channel\nI lift & cook" in result
    assert "UNVERIFIED EXTERNAL CONTENT" in result
    router_module.web_extractor.extract.assert_not_awaited()
