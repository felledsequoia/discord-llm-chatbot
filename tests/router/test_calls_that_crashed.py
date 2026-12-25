"""Router paths that raised a TypeError the moment a message reached them. [REH]"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from bot.action import BotAction
from bot.modality import InputItem
from bot.router import Router
from bot.video_ingest import VideoIngestError


@pytest.fixture
def router():
    bot = Mock()
    bot.config = {}
    return Router(bot)


async def test_a_txt_file_sent_with_a_picture_is_read(router) -> None:
    note = SimpleNamespace(filename="message.txt", content_type="text/plain", size=20, read=AsyncMock(return_value=b"line one\n  line two"))
    picture = SimpleNamespace(filename="cat.png", content_type="image/png", size=10)
    message = Mock(id=1, attachments=[note, picture], content="compare these")
    with (
        patch.object(router, "_process_image_attachment", AsyncMock(return_value=BotAction(content="a cat"))),
        patch.object(router, "_record_turn_derived", AsyncMock()),
        patch("bot.router.brain_infer", AsyncMock(return_value=BotAction(content="ok"))) as brain,
    ):
        await router._flow_process_attachments_multimodal(message)

    prompt = brain.await_args.args[0]
    assert "compare these" in prompt
    assert "line one\n  line two" in prompt
    assert "a cat" in prompt


async def test_a_tweet_without_video_falls_back_to_its_text(router) -> None:
    url = "https://x.com/someone/status/2135874209913946403"
    with (
        patch("bot.router.hear_infer_from_url", Mock(side_effect=VideoIngestError("No video could be found in this tweet"))),
        patch.object(router, "_resolve_x_media", AsyncMock(return_value={"kind": "unknown"})),
        patch.object(router, "_resolve_and_probe_twitter_images", AsyncMock(return_value=("1", []))),
        patch.object(router, "_handle_general_url", AsyncMock(return_value="the tweet's words")) as general,
    ):
        assert await router._handle_video_url(InputItem("video_url", url, 0)) == "the tweet's words"
    assert general.await_args.args[0].payload == url
