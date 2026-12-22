"""Whole-tweet fxtwitter fallback when the syndication CDN refuses every endpoint. [REH]

Regression for 2026-12-22: tweet-result 403 "Forbidden." (needs the embed
widget's obfuscated per-id params) and widgets/tweet 404 -> x.text.miss -> the
bot told the user "that x link is dead".
"""

from __future__ import annotations

import logging

from bot.router import Router
from bot.router_components.x_routing import (
    extract_syndication_text,
    syndication_has_usable_payload,
    syndication_media_hint_keys,
    syndication_payload_from_fxtwitter,
)

FX = {
    "code": 200,
    "tweet": {
        "id": "2135074344657178728",
        "text": "The manufactured push for AI regulation is regulatory capture.",
        "author": {"name": "Haz", "screen_name": "InfraHaz"},
        "created_at": "Mon Dec 21 18:06:06 +0000 2026",
        "lang": "en",
        "media": {
            "photos": [{"url": "https://pbs.twimg.com/media/a.jpg"}],
            "videos": [{"url": "https://video.twimg.com/v.mp4", "format": "video/mp4"}],
        },
        "quote": {"text": "quoted body", "author": {"name": "Q", "screen_name": "q"}},
    },
}


def _usable(data) -> bool:
    return syndication_has_usable_payload(data, extract_text=extract_syndication_text, media_hint_keys=syndication_media_hint_keys())


def test_converts_fxtwitter_to_syndication_shape() -> None:
    data = syndication_payload_from_fxtwitter(FX)
    assert data is not None and _usable(data)
    assert data["text"].startswith("The manufactured push")
    assert data["user"] == {"name": "Haz", "screen_name": "InfraHaz"}
    assert data["photos"] == [{"url": "https://pbs.twimg.com/media/a.jpg"}]
    assert data["video"]["variants"][0]["src"] == "https://video.twimg.com/v.mp4"
    assert data["quoted_tweet"]["text"] == "quoted body"
    assert "note_tweet" not in data


def test_note_tweet_marks_full_text() -> None:
    fx = {"tweet": {**FX["tweet"], "is_note_tweet": True, "media": None, "quote": None}}
    data = syndication_payload_from_fxtwitter(fx)
    assert data is not None and data["note_tweet"] == {"text": FX["tweet"]["text"]}


def test_empty_or_bad_payloads_give_none() -> None:
    assert syndication_payload_from_fxtwitter({"code": 404, "message": "NOT_FOUND"}) is None
    assert syndication_payload_from_fxtwitter({"tweet": {"text": "  "}}) is None
    assert syndication_payload_from_fxtwitter("nope") is None


class _Resp:
    def __init__(self, status_code: int, payload) -> None:
        self.status_code, self._payload = status_code, payload

    def json(self):
        return self._payload


class _Stub:
    logger = logging.getLogger("test.fx_fallback")

    def _build_x_syn_quick_request_config(self):
        return None


def _patch(monkeypatch, resp) -> None:
    class _Client:
        async def get(self, url, **kwargs):
            if isinstance(resp, Exception):
                raise resp
            return resp

    async def fake():
        return _Client()

    monkeypatch.setattr("bot.router.get_http_client", fake)


async def test_router_fallback_returns_payload(monkeypatch) -> None:
    _patch(monkeypatch, _Resp(200, FX))
    data = await Router._syndication_from_fxtwitter(_Stub(), "2135074344657178728")
    assert data and data["user"]["screen_name"] == "InfraHaz"


async def test_router_fallback_non_200_and_errors_return_none(monkeypatch) -> None:
    _patch(monkeypatch, _Resp(404, {}))
    assert await Router._syndication_from_fxtwitter(_Stub(), "1") is None
    _patch(monkeypatch, RuntimeError("boom"))
    assert await Router._syndication_from_fxtwitter(_Stub(), "1") is None
