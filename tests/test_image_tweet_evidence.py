"""Image tweets: text and pictures both reach the model. All network calls are faked."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest

from bot.router import Router


class TestTweetTextSurvivesImageTrouble:
    """The tweet's own words must reach the model whatever happens to its images. [REH]

    Live 2026-12-24: a 3,070-character post quoting a photo tweet was sent here with no
    photos of its own; only a warning came back and the reply was filler.
    """

    URL = "https://x.com/someone/status/2135874209913946403"
    LONG = "the actual argument of the post. " * 90

    @pytest.fixture
    def router(self):
        bot = Mock()
        bot.config = {"VISION_OCR_ENABLE": "true"}
        router = Router(bot)
        router.logger = Mock()
        return router

    def _quote_tweet(self, photos: int) -> dict:
        images = [{"url": f"https://pbs.twimg.com/media/q{i}.jpg"} for i in range(photos)]
        return {
            "text": self.LONG,
            "note_tweet": {"text": self.LONG},
            "user": {"screen_name": "someone"},
            "quoted_tweet": {"text": "the quoted words", "photos": images, "user": {"screen_name": "q"}},
        }

    async def test_images_of_a_quoted_tweet_are_described(self, router) -> None:
        with patch.object(router, "_vl_describe_image_from_url", new_callable=AsyncMock, return_value="a red car") as vision:
            out = await router._handle_image_only_tweet(self.URL, self._quote_tweet(7))
        assert self.LONG.strip() in out
        assert "the quoted words" in out
        assert "a red car" in out
        assert "(from the quoted tweet)" in out
        assert vision.await_count == 4  # capped

    async def test_text_is_kept_when_no_image_can_be_analysed(self, router) -> None:
        with patch.object(router, "_vl_describe_image_from_url", new_callable=AsyncMock, side_effect=RuntimeError("down")):
            out = await router._handle_image_only_tweet(self.URL, self._quote_tweet(1))
        assert self.LONG.strip() in out
        assert "could not be analysed" in out
        assert "⚠️" not in out

    async def test_text_is_kept_when_there_are_no_images_after_all(self, router) -> None:
        out = await router._handle_image_only_tweet(self.URL, self._quote_tweet(0))
        assert self.LONG.strip() in out
        assert "⚠️" not in out

    async def test_images_are_described_at_the_same_time(self, router) -> None:
        both_started = asyncio.Event()
        started = 0

        async def describe(url: str, *, prompt: str) -> str:
            nonlocal started
            started += 1
            if started == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), timeout=2)
            return "seen first" if "q0.jpg" in url else "seen second"

        with patch.object(router, "_vl_describe_image_from_url", side_effect=describe):
            out = await router._handle_image_only_tweet(self.URL, self._quote_tweet(2))
        assert out.index("seen first") < out.index("seen second")

    async def test_a_hanging_image_does_not_hold_back_the_text(self, router, monkeypatch) -> None:
        """Live 2026-12-24: with the vision models down the images took 126 s, past the item budget."""
        monkeypatch.setattr("bot.router.TWEET_IMAGES_BUDGET_S", 0.05)

        async def describe(url: str, *, prompt: str) -> str:
            if "q0.jpg" in url:
                await asyncio.sleep(30)
            return "a red car"

        with patch.object(router, "_vl_describe_image_from_url", side_effect=describe):
            out = await asyncio.wait_for(router._handle_image_only_tweet(self.URL, self._quote_tweet(2)), 5)
        assert self.LONG.strip() in out
        assert "a red car" in out  # the image that did finish is still used
