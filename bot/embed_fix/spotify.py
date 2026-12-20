"""Preview cards for Spotify links that FxSpotify cannot serve.

FxSpotify only proxies track pages (album, playlist, episode, show and artist
URLs 404). For those kinds the bot reads the public open.spotify.com page's
Open Graph tags and replies with its own embed that links to the Spotify page.

Tracks play inline because FxSpotify's og:video is the track's 30 s preview MP3.
A bot embed cannot carry video, so for the other kinds the bot reads the
public player page (open.spotify.com/embed/<kind>/<id>, no API key) for the
first track's (or a show's) preview MP3 and attaches it: Discord shows an
inline audio player under the card.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

import aiohttp
import discord

from bot.utils.logging import get_logger

from .instagram import MediaFile, parse_og, read_capped

logger = get_logger(__name__)

SPOTIFY_TIMEOUT_S = 6.0
SPOTIFY_COLOR = 0x1DB954
# Spotify only ships og: tags to crawler user agents; a browser UA gets a bare JS shell.
_USER_AGENT = "Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)"
_FIELD_MAX = 256
_DESCRIPTION_MAX = 4096
_MAX_PAGE_BYTES = 512_000
# Player page carries the track list (+ preview URLs) in __NEXT_DATA__; playlists run ~90 KB.
_MAX_EMBED_PAGE_BYTES = 1_500_000
# A 30 s 96 kbps preview is ~360 KB; anything far bigger is not a preview.
_MAX_PREVIEW_BYTES = 2_000_000
_PREVIEW_HOST = "p.scdn.co"
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
_UNSAFE_NAME = re.compile(r"[^\w\- .()&',!?]+")


@dataclass(frozen=True, slots=True)
class Preview:
    title: str
    url: str


@dataclass(slots=True)
class SpotifyCards:
    cards: list[discord.Embed]
    files: list[MediaFile]


def build_embed(og: Mapping[str, str], url: str) -> discord.Embed | None:
    """Embed from a page's Open Graph tags, or None when there is no title."""
    title = (og.get("og:title") or "").strip()
    if not title:
        return None
    embed = discord.Embed(
        title=title[:_FIELD_MAX],
        description=(og.get("og:description") or "")[:_DESCRIPTION_MAX] or None,
        url=url,
        color=SPOTIFY_COLOR,
    )
    embed.set_footer(text="Spotify")
    image = og.get("og:image")
    if image and image.startswith("https://"):
        embed.set_image(url=image)
    return embed


async def _fetch_og(session: aiohttp.ClientSession, url: str) -> dict[str, str] | None:
    try:
        async with session.get(url) as resp:
            if resp.status != 200:
                logger.debug(f"embed_fix.spotify.page_status | url={url} status={resp.status}")
                return None
            raw = await read_capped(resp, _MAX_PAGE_BYTES)
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        logger.debug(f"embed_fix.spotify.page_failed | url={url} error={exc}")
        return None
    return parse_og(raw.decode("utf-8", errors="replace"))


def parse_preview(html: str) -> Preview | None:
    """First playable preview on a player page: the first track with one, else the entity's own (shows)."""
    m = _NEXT_DATA.search(html)
    if not m:
        return None
    try:
        entity = json.loads(m.group(1))["props"]["pageProps"]["state"]["data"]["entity"]
    except (ValueError, KeyError, TypeError):
        return None
    candidates = [*(entity.get("trackList") or []), entity]
    for item in candidates:
        url = ((item or {}).get("audioPreview") or {}).get("url") or ""
        if urlsplit(url).scheme == "https" and urlsplit(url).hostname == _PREVIEW_HOST:
            return Preview(title=str(item.get("title") or item.get("name") or "preview"), url=url)
    return None


def _embed_page_url(url: str) -> str:
    parts = urlsplit(url)
    return f"https://open.spotify.com/embed{parts.path}"


def _preview_filename(title: str) -> str:
    stem = _UNSAFE_NAME.sub("", title).strip(" .")[:80] or "preview"
    return f"{stem} (preview).mp3"


async def _get_bytes(session: aiohttp.ClientSession, url: str, limit: int) -> bytes | None:
    try:
        async with session.get(url) as resp:
            if resp.status != 200:
                logger.debug(f"embed_fix.spotify.fetch_status | url={url} status={resp.status}")
                return None
            return await read_capped(resp, limit)
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        logger.debug(f"embed_fix.spotify.fetch_failed | url={url} error={exc}")
        return None


async def _fetch_preview(session: aiohttp.ClientSession, url: str) -> MediaFile | None:
    page = await _get_bytes(session, _embed_page_url(url), _MAX_EMBED_PAGE_BYTES)
    preview = parse_preview(page.decode("utf-8", errors="replace")) if page else None
    if preview is None:
        return None
    data = await _get_bytes(session, preview.url, _MAX_PREVIEW_BYTES + 1)
    if not data or len(data) > _MAX_PREVIEW_BYTES:
        return None
    return MediaFile(_preview_filename(preview.title), data)


async def _no_preview() -> None:
    return None


async def build_cards(urls: list[str], *, previews: bool = False) -> SpotifyCards:
    """Cards for Spotify page URLs (+ first-track preview MP3s when allowed); failures are dropped."""
    if not urls:
        return SpotifyCards([], [])
    timeout = aiohttp.ClientTimeout(total=SPOTIFY_TIMEOUT_S)
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": _USER_AGENT}) as session:
        pages, files = await asyncio.gather(
            asyncio.gather(*(_fetch_og(session, url) for url in urls)),
            asyncio.gather(*((_fetch_preview(session, url) if previews else _no_preview()) for url in urls)),
        )
    out = SpotifyCards([], [])
    for og, url, file in zip(pages, urls, files, strict=True):
        card = build_embed(og, url) if og else None
        if card is None:
            continue
        out.cards.append(card)
        if file is not None:
            out.files.append(file)
    if len(out.cards) < len(urls):
        logger.info(f"embed_fix.spotify.lookup_failed | requested={len(urls)} built={len(out.cards)}")
    if previews and len(out.files) < len(out.cards):
        logger.info(f"embed_fix.spotify.preview_missing | cards={len(out.cards)} previews={len(out.files)}")
    return out
