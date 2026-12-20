"""Spotify non-track links: bot-built cards from open.spotify.com Open Graph tags."""

from __future__ import annotations

import asyncio
import json
from typing import cast

import aiohttp
import discord

from bot.embed_fix import spotify
from bot.embed_fix.instagram import parse_og, read_capped

PLAYLIST = "https://open.spotify.com/playlist/6wuyJaMQZPViOk27wS9GIM"
OG_HTML = (
    '<html><head><meta property="og:title" content="weekly"/>'
    '<meta property="og:description" content="Playlist · mir · 30 items"/>'
    '<meta property="og:image" content="https://image-cdn-ak.spotifycdn.com/image/abc"/>'
    "</head></html>"
)


def test_build_embed_uses_og_title_description_and_image() -> None:
    embed = spotify.build_embed(parse_og(OG_HTML), PLAYLIST)
    assert isinstance(embed, discord.Embed)
    assert embed.title == "weekly"
    assert embed.description == "Playlist · mir · 30 items"
    assert embed.url == PLAYLIST
    assert embed.image.url == "https://image-cdn-ak.spotifycdn.com/image/abc"
    assert embed.color is not None and embed.color.value == spotify.SPOTIFY_COLOR


def test_build_embed_without_title_is_dropped() -> None:
    assert spotify.build_embed({"og:description": "x"}, PLAYLIST) is None


def test_build_embed_ignores_non_https_image() -> None:
    embed = spotify.build_embed({"og:title": "t", "og:image": "http://insecure/x.jpg"}, PLAYLIST)
    assert embed is not None
    assert embed.image.url is None


def test_build_cards_empty_input_makes_no_request() -> None:
    out = asyncio.run(spotify.build_cards([], previews=True))
    assert out.cards == [] and out.files == []


class _FakeStream:
    """Mimics aiohttp StreamReader.read(n): returns at most n bytes, possibly fewer."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def read(self, n: int) -> bytes:
        if not self._chunks:
            return b""
        head, rest = self._chunks[0][:n], self._chunks[0][n:]
        if rest:
            self._chunks[0] = rest
        else:
            self._chunks.pop(0)
        return head


class _FakeResp:
    def __init__(self, chunks: list[bytes]) -> None:
        self.content = _FakeStream(chunks)


def test_read_capped_loops_past_short_chunks() -> None:
    # StreamReader.read(n) can return a short first chunk; the og:image tag lives in the tail.
    resp = cast(aiohttp.ClientResponse, _FakeResp([b"<meta a>", b"<meta og:image>"]))
    assert asyncio.run(read_capped(resp, 1024)) == b"<meta a><meta og:image>"


def test_read_capped_stops_at_limit() -> None:
    resp = cast(aiohttp.ClientResponse, _FakeResp([b"abcdef", b"ghijkl"]))
    assert asyncio.run(read_capped(resp, 8)) == b"abcdefgh"


def _player_page(entity: dict) -> str:
    data = {"props": {"pageProps": {"state": {"data": {"entity": entity}}}}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>'


MP3 = "https://p.scdn.co/mp3-preview/abc"


def test_parse_preview_takes_first_track_with_a_preview() -> None:
    page = _player_page({"trackList": [{"title": "No Preview"}, {"title": "Song B", "audioPreview": {"url": MP3}}]})
    assert spotify.parse_preview(page) == spotify.Preview("Song B", MP3)


def test_parse_preview_falls_back_to_entity_preview_for_shows() -> None:
    page = _player_page({"name": "Ep 1", "audioPreview": {"url": MP3}})
    assert spotify.parse_preview(page) == spotify.Preview("Ep 1", MP3)


def test_parse_preview_rejects_foreign_hosts_and_bad_pages() -> None:
    foreign = {"trackList": [{"title": "x", "audioPreview": {"url": "https://evil.example/a.mp3"}}]}
    assert spotify.parse_preview(_player_page(foreign)) is None
    assert spotify.parse_preview("<html>no data</html>") is None
    assert spotify.parse_preview('<script id="__NEXT_DATA__">{not json</script>') is None


def test_embed_page_url_and_filename() -> None:
    assert spotify._embed_page_url(PLAYLIST) == "https://open.spotify.com/embed/playlist/6wuyJaMQZPViOk27wS9GIM"
    assert spotify._preview_filename('Stop The Wedding! / "x"') == "Stop The Wedding!  x (preview).mp3"
    assert spotify._preview_filename("///") == "preview (preview).mp3"


def _fake_network(monkeypatch, pages: dict) -> list:
    calls: list = []

    async def fake_get(_session, url, _limit):
        calls.append(url)
        return pages.get(url)

    async def fake_og(_session, _url):
        return parse_og(OG_HTML)

    monkeypatch.setattr(spotify, "_get_bytes", fake_get)
    monkeypatch.setattr(spotify, "_fetch_og", fake_og)
    return calls


def test_build_cards_attaches_first_track_preview(monkeypatch) -> None:
    page = _player_page({"trackList": [{"title": "Song A", "audioPreview": {"url": MP3}}]}).encode()
    _fake_network(monkeypatch, {spotify._embed_page_url(PLAYLIST): page, MP3: b"ID3audio"})
    out = asyncio.run(spotify.build_cards([PLAYLIST], previews=True))
    assert [c.title for c in out.cards] == ["weekly"]
    assert [(f.filename, f.data) for f in out.files] == [("Song A (preview).mp3", b"ID3audio")]


def test_build_cards_without_previews_skips_player_page(monkeypatch) -> None:
    calls = _fake_network(monkeypatch, {})
    out = asyncio.run(spotify.build_cards([PLAYLIST]))
    assert len(out.cards) == 1 and out.files == [] and calls == []


def test_build_cards_drops_oversized_preview_but_keeps_card(monkeypatch) -> None:
    page = _player_page({"trackList": [{"title": "Big", "audioPreview": {"url": MP3}}]}).encode()
    big = b"x" * (spotify._MAX_PREVIEW_BYTES + 1)
    _fake_network(monkeypatch, {spotify._embed_page_url(PLAYLIST): page, MP3: big})
    out = asyncio.run(spotify.build_cards([PLAYLIST], previews=True))
    assert len(out.cards) == 1 and out.files == []
