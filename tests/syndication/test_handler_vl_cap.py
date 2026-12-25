import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from bot.syndication import handler
from bot.syndication.handler import handle_twitter_syndication_to_vl


async def _download(_image, path: str) -> bool:
    Path(path).write_bytes(b"img")
    return True


@pytest.mark.asyncio
async def test_syndication_vl_caps_to_one_image_by_default(monkeypatch) -> None:
    # Keep global cap high to prove X-specific cap defaults to 1.
    monkeypatch.setenv("VL_MAX_IMAGES", "4")
    monkeypatch.delenv("X_SYNDICATION_VL_MAX_IMAGES", raising=False)
    monkeypatch.setattr(handler, "download_robust_image", _download)

    captured = {}

    async def _fake_unified(temp_paths, user_caption, intent):
        captured["count"] = len(temp_paths)
        captured["caption"] = user_caption
        captured["intent"] = intent
        return SimpleNamespace(content="OK")

    tweet_json = {
        "text": "tweet caption",
        "photos": [
            {"url": "https://pbs.twimg.com/media/a.jpg?name=orig"},
            {"url": "https://pbs.twimg.com/media/b.jpg?name=orig"},
            {"url": "https://pbs.twimg.com/media/c.jpg?name=orig"},
        ],
    }

    result = await handle_twitter_syndication_to_vl(
        tweet_json=tweet_json,
        url="https://x.com/user/status/1",
        unified_vl_pipeline_func=_fake_unified,
    )

    assert result == "OK"
    assert captured["count"] == 1
    assert captured["caption"] == "tweet caption"
    assert captured["intent"] == "Tweet analysis"


@pytest.mark.asyncio
async def test_syndication_vl_cap_respects_x_env_override(monkeypatch) -> None:
    monkeypatch.setenv("VL_MAX_IMAGES", "4")
    monkeypatch.setenv("X_SYNDICATION_VL_MAX_IMAGES", "2")
    monkeypatch.setattr(handler, "download_robust_image", _download)

    captured = {}

    async def _fake_unified(temp_paths, user_caption, intent):
        captured["count"] = len(temp_paths)
        return SimpleNamespace(content="OK")

    tweet_json = {
        "text": "tweet caption",
        "photos": [
            {"url": "https://pbs.twimg.com/media/a.jpg?name=orig"},
            {"url": "https://pbs.twimg.com/media/b.jpg?name=orig"},
            {"url": "https://pbs.twimg.com/media/c.jpg?name=orig"},
        ],
    }

    result = await handle_twitter_syndication_to_vl(
        tweet_json=tweet_json,
        url="https://x.com/user/status/1",
        unified_vl_pipeline_func=_fake_unified,
    )

    assert result == "OK"
    assert captured["count"] == 2


async def test_no_picture_is_left_behind(monkeypatch) -> None:
    """Being called off during a download left the file in the temp folder for good."""
    monkeypatch.setattr(handler, "download_robust_image", _download)
    seen: list[Path] = []

    async def _called_off(paths, _caption, _intent):
        seen.extend(Path(path) for path in paths)
        assert all(path.read_bytes() == b"img" for path in seen)
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await handle_twitter_syndication_to_vl({"text": "hi", "photos": [{"url": "https://pbs.twimg.com/media/a.jpg"}]}, "https://x.com/user/status/1", _called_off)
    assert seen
    assert not any(path.exists() for path in seen)


async def test_a_picture_on_our_own_network_is_not_fetched() -> None:
    async def _never(*_args):
        raise AssertionError("there is no picture to look at")

    answer = await handle_twitter_syndication_to_vl({"text": "hi", "photos": [{"url": "http://127.0.0.1:9/a.jpg"}]}, "https://x.com/user/status/1", _never)
    assert answer == "hi\n\n(Got this post, but its pictures could not be loaded.)"


@pytest.mark.parametrize(
    ("words", "answer"), [("the shop closes on friday", "the shop closes on friday\n\n(Got this post, but its pictures could not be looked at.)"), ("", "Got this post, but its pictures could not be looked at.")]
)
async def test_the_words_of_a_post_survive_a_picture_model_that_fails(monkeypatch, words, answer) -> None:
    monkeypatch.setattr(handler, "download_robust_image", _download)

    async def _down(*_args):
        raise RuntimeError("503 from https://provider.example/v1")

    post = {"text": words, "photos": [{"url": "https://pbs.twimg.com/media/a.jpg"}]}
    assert await handle_twitter_syndication_to_vl(post, "https://x.com/user/status/1", _down) == answer
