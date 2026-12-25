"""An X link is read with one fxtwitter request; other sources only stand in for it. [REH][PA]"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import httpx
import pytest

from bot.exceptions import NoAudioStreamError
from bot.modality import InputItem
from bot.router import X_POST_TIMEOUT_S, BotAction, Router
from bot.router_components import fxtwitter_gone_reason, has_visual_facts_section

ID = "2135074344657178728"
URL = f"https://x.com/ann/status/{ID}"
V2, V1 = f"fxtwitter.com/2/conversation/{ID}", f"fxtwitter.com/status/{ID}"
OEMBED = {"html": "<blockquote><p>words from oembed</p></blockquote>", "author_name": "Ann", "author_url": "https://x.com/ann"}


def _status(text: str = "the linked words", post_id: str = ID, **extra) -> dict:
    return {"type": "status", "id": post_id, "text": text, "author": {"screen_name": "ann", "name": "Ann"}, **extra}


PART_TWO = _status("part two", "2135074344657178999")
VIDEO = {"videos": [{"url": "https://video.twimg.com/v.mp4", "format": "video/mp4"}]}
PHOTOS = {"photos": [{"url": f"https://pbs.twimg.com/media/{n}.jpg"} for n in ("one", "two")]}


def _reply(status: dict, *others: dict) -> tuple[int, dict]:
    replies = [{**other, "replying_to": {"screen_name": "ann", "status": status["id"]}} for other in others]
    return 200, {"code": 200, "status": status, "thread": [status], "replies": replies}


class _Client:
    """Answers by a part of the URL and records each request."""

    def __init__(self, answers: dict) -> None:
        self.answers, self.urls = answers, []

    async def get(self, url: str, **_kwargs):
        self.urls.append(url)
        answer = next((a for part, a in self.answers.items() if part in url), (404, {}))
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(status_code=answer[0], json=lambda: answer[1], text="")


@pytest.fixture
def read(monkeypatch):
    """read(answers, **config) -> what the link handler returns, the client and the STT mock."""

    async def _read(answers: dict, **config):
        client, stt = _Client(answers), AsyncMock(return_value={"transcription": "spoken words"})
        monkeypatch.setattr("bot.router.get_http_client", AsyncMock(return_value=client))
        monkeypatch.setattr("bot.router.hear_infer_from_url", stt)
        monkeypatch.setattr(Router, "_resolve_x_media", AsyncMock(return_value={"kind": "unknown"}))
        router = Router(SimpleNamespace(config={"X_API_ENABLED": False, "TWITTER_UNROLL_ENABLED": True, **config}, tts_manager=None, loop=None, system_prompts={}))
        text = await router._handle_general_url(InputItem(source_type="url", payload=URL, order_index=0))
        return SimpleNamespace(text=text, urls=client.urls, stt=stt, router=router, client=client)

    return _read


async def test_text_post_takes_one_request_and_no_transcription(read) -> None:
    got = await read({V2: _reply(_status())})
    assert "the linked words" in got.text
    assert len(got.urls) == 1 and V2 in got.urls[0]
    got.stt.assert_not_awaited()


async def test_text_thread_is_read_whole_and_in_order(read) -> None:
    got = await read({V2: _reply(_status(), PART_TWO)})
    assert "[1/2] the linked words" in got.text and "[2/2] part two" in got.text and len(got.urls) == 1
    assert "The post above" not in got.text


async def test_video_post_gives_its_transcript_and_then_the_thread(read) -> None:
    got = await read({V2: _reply(_status(media=VIDEO), PART_TWO)})
    assert got.text.index("spoken words") < got.text.index("part two")
    assert got.text.count("the linked words") == 1 and "The post above is [1/2]" in got.text


async def test_unroll_off_gives_the_post_alone(read) -> None:
    got = await read({V2: _reply(_status(), PART_TWO)}, TWITTER_UNROLL_ENABLED=False)
    assert "the linked words" in got.text and "part two" not in got.text


async def test_article_body_reaches_the_model(read) -> None:
    article = {"id": "77", "title": "How to write", "preview_text": "Start here", "content": {"blocks": [{"text": "The long body.", "type": "unstyled"}, {"text": " ", "type": "atomic"}]}}
    got = await read({V2: _reply(_status("", article=article))})
    assert "How to write" in got.text and "The long body." in got.text and len(got.urls) == 1
    got.stt.assert_not_awaited()


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ({"type": "tombstone", "reason": "private", "message": "This post is from a private account"}, "This post is from a private account"),
        (None, "This post was deleted or never existed"),
    ],
)
async def test_dead_post_says_why_and_nobody_else_is_asked(read, status, reason) -> None:
    got = await read({V2: (404, {"code": 404, "status": status, "thread": None, "author": None})})
    assert reason in got.text and len(got.urls) == 1
    assert await got.router._get_tweet_via_syndication(ID) is None
    assert len(got.urls) == 1  # remembered
    got.stt.assert_not_awaited()


async def test_a_removed_route_is_not_a_dead_post(read) -> None:
    assert fxtwitter_gone_reason({"code": 404, "message": "Not found"}) is None
    got = await read({V2: (404, {"code": 404, "message": "Not found"}), V1: (200, {"code": 200, "tweet": _status("still here")})})
    assert "still here" in got.text


@pytest.mark.parametrize("cdn", [(403, {}), httpx.ConnectError("down"), (200, {"user": {}})])
async def test_silent_fxtwitter_leaves_the_oembed_text_and_is_not_asked_twice(read, cdn) -> None:
    got = await read({"api.fxtwitter.com": httpx.ReadTimeout("slow"), "cdn.syndication": cdn, "oembed": (200, OEMBED)})
    assert "words from oembed" in got.text
    assert sum("fxtwitter.com" in u for u in got.urls) == 1


async def test_video_route_gets_the_thread_too(read) -> None:
    got = await read({V2: _reply(_status(), PART_TWO)})
    data = await got.router._x_tweet_data_for(URL)
    assert data is not None and [p.text for p in data["thread"].posts] == ["the linked words", "part two"]
    assert len(got.urls) == 1  # the post came from the cache


# --- from the Discord message to the model's prompt -----------------------------


@pytest.fixture(params=["direct message", "server message"])
def share(monkeypatch, request):
    """share(answers, text, stt) -> what the model is asked for a message with an X link.

    A direct message, or one that starts with a mention, takes another route than the rest.
    """
    in_dm = request.param == "direct message"

    async def _share(answers: dict, text: str = f"thoughts? {URL}", stt: AsyncMock | None = None):
        client = _Client(answers)
        monkeypatch.setattr("bot.router.get_http_client", AsyncMock(return_value=client))
        monkeypatch.setattr("bot.router.hear_infer_from_url", stt or AsyncMock(return_value={"transcription": "spoken words"}))
        monkeypatch.setattr(Router, "_vl_describe_image_from_url", AsyncMock(side_effect=lambda url, **_: f"a picture of {url}"))
        config = {"X_API_ENABLED": False, "TWITTER_UNROLL_ENABLED": True, "VIDEO_STILL_VL_ENABLED": False}
        me = SimpleNamespace(id=1)
        router = Router(SimpleNamespace(config=config, user=me, tts_manager=None, loop=None, system_prompts={}))
        model, notes = AsyncMock(return_value=BotAction(content="ok")), AsyncMock()
        router._flow_process_text = router._invoke_text_flow = model
        router._record_turn_derived = notes
        channel = MagicMock(spec=discord.DMChannel if in_dm else discord.TextChannel)
        guild = None if in_dm else MagicMock(spec=discord.Guild, id=9)
        message = MagicMock(spec=discord.Message, id=77, guild=guild, channel=channel, content=text if in_dm else f"{text} <@1>", reference=None)
        message.author = MagicMock(spec=discord.User, id=5, bot=False)
        message.attachments, message.embeds, message.mentions, message.stickers, message.message_snapshots = [], [], [] if in_dm else [me], [], []
        action = await router.dispatch_message(message)
        call = model.await_args
        prompt = str(call.kwargs.get("content") or call.args[0]) if call else ""
        return SimpleNamespace(in_dm=in_dm, prompt=prompt, action=action, urls=client.urls, notes=[n["text"] for c in notes.await_args_list for n in c.args[1] if n])

    return _share


async def test_shared_text_post_costs_one_request(share) -> None:
    stt = AsyncMock()
    got = await share({V2: _reply(_status())}, stt=stt)
    assert "the linked words" in got.prompt and "thoughts?" in got.prompt
    assert len(got.urls) == 1
    stt.assert_not_awaited()


async def test_shared_photo_post_shows_every_photo_and_the_thread(share) -> None:
    got = await share({V2: _reply(_status(media=PHOTOS), PART_TWO)})
    for part in ("media/one.jpg", "media/two.jpg", "the linked words", "part two", "thoughts?"):
        assert part in got.prompt
    assert has_visual_facts_section(got.prompt)
    assert len(got.urls) == 1
    assert "media/two.jpg" in got.notes[0] and "part two" in got.notes[0]


async def test_photos_of_a_quoted_post_are_shown_too(share) -> None:
    quote = _status("the quoted words", "2135074344657170002", media=PHOTOS)
    got = await share({V2: _reply(_status(quote=quote))})
    for part in ("media/one.jpg", "media/two.jpg", "the linked words", "the quoted words"):
        assert part in got.prompt
    assert len(got.urls) == 1


async def test_video_of_a_quoted_post_is_heard(share) -> None:
    stt = AsyncMock(return_value={"transcription": "spoken words"})
    got = await share({V2: _reply(_status(quote=_status("the quoted words", "2135074344657170002", media=VIDEO)))}, stt=stt)
    for part in ("spoken words", "the linked words", "the quoted words"):
        assert part in got.prompt
    assert "video.twimg.com/v.mp4" in stt.await_args.args[0]


async def test_shared_video_post_and_its_note_hold_the_thread(share) -> None:
    got = await share({V2: _reply(_status(media=VIDEO), PART_TWO)})
    assert "spoken words" in got.prompt and "part two" in got.prompt and "thoughts?" in got.prompt
    assert "spoken words" in got.notes[0] and "part two" in got.notes[0]
    assert len(got.urls) == 1


@pytest.mark.parametrize(
    ("error", "why"),
    [(TimeoutError(), "took too long"), (RuntimeError("STT is down"), "could not be transcribed"), (NoAudioStreamError("no audio stream"), "has no sound")],
)
async def test_video_nobody_could_hear_is_answered_from_the_words(share, error, why) -> None:
    got = await share({V2: _reply(_status(media=VIDEO), PART_TWO)}, stt=AsyncMock(side_effect=error))
    assert "the linked words" in got.prompt and "part two" in got.prompt and why in got.prompt


async def test_video_nobody_speaks_in_is_answered_from_the_words(share) -> None:
    got = await share({V2: _reply(_status(media=VIDEO))}, stt=AsyncMock(return_value={"transcription": ""}))
    assert "the linked words" in got.prompt and "No speech was made out" in got.prompt


async def test_wordless_video_nobody_could_hear_is_reported(share) -> None:
    got = await share({V2: _reply(_status("", media=VIDEO))}, stt=AsyncMock(side_effect=RuntimeError("STT is down")))
    if got.in_dm:
        assert "could not be processed" in got.prompt
    else:
        assert not got.prompt and "couldn't transcribe" in got.action.content


async def test_each_link_of_a_message_is_read(share) -> None:
    other = "2135074344657170001"
    answers = {V2: _reply(_status(media=VIDEO)), other: _reply(_status("the second post", other))}
    got = await share(answers, f"compare {URL} and https://x.com/bob/status/{other}")
    assert "the linked words" in got.prompt and "the second post" in got.prompt


async def test_dead_post_is_looked_up_once_per_message(share) -> None:
    got = await share({V2: (404, {"code": 404, "status": None, "thread": None})})
    assert "deleted or never existed" in got.prompt and len(got.urls) == 1


async def test_a_slow_fxtwitter_still_leaves_time_for_the_fallback(share, monkeypatch) -> None:
    limits, around_the_request, wait_for = [], [], asyncio.wait_for

    async def _wait_for(aw, timeout=None):
        limits.append(timeout)
        return await wait_for(aw, timeout)

    async def _get(self, url, **_kwargs):
        around_the_request.extend(limits)
        return SimpleNamespace(status_code=200, json=lambda: _reply(_status())[1], text="")

    monkeypatch.setattr("bot.router.asyncio.wait_for", _wait_for)
    monkeypatch.setattr(_Client, "get", _get)
    await share({})
    assert around_the_request and min(around_the_request) > X_POST_TIMEOUT_S
