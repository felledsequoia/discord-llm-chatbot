"""Auto-translate foreign-language tweets in embed fixes.

vxtwitter / fxtwitter translate a tweet when the link ends in a language code
(``.../status/123/en``). The bot looks up the tweet language and appends the
target code only when the tweet is in another language. English tweets keep a
plain link. A lookup failure keeps the plain link too, so translation never
blocks or breaks the fix.

X's own oEmbed answers first (~0.2 s). FxTwitter's API (~2.2 s) is asked only
when oEmbed cannot say. Both named the same language for all 190 tweets that
both could read on 2026-12-25. [PA][REH]
"""

from __future__ import annotations

import asyncio
import dataclasses
import html
import re
from collections.abc import Mapping
from typing import Any

import aiohttp

from bot.utils.logging import get_logger

from .sites import EmbedFix

logger = get_logger(__name__)

OEMBED_API = "https://publish.x.com/oembed"
TWEET_API = "https://api.fxtwitter.com/status/{tweet_id}"
OEMBED_TIMEOUT_S = 1.5
TRANSLATE_TIMEOUT_S = 4.0
DEFAULT_TARGET_LANG = "en"
_USER_AGENT = "Mozilla/5.0 (compatible; discord-llm-chatbot embed-fix)"
_TARGET_RE = re.compile(r"^[a-z]{2}$")
# Only a plain status link qualifies: a link that already ends in /en, /ja or
# /original keeps the poster's choice.
_PLAIN_TWEET_RE = re.compile(r"^https://[^/]+/[A-Za-z0-9_]+(?:/web)?/status/(?P<id>\d+)$")
# Twitter's non-language codes: undetermined, no text, media/hashtag/mention/
# cashtag/emoji-only tweets. Translating these does nothing useful.
NON_LANGUAGE_CODES = frozenset({"und", "zxx", "qme", "qht", "qam", "qct", "qst", "art"})
# FxTwitter sometimes reports no language at all (seen on a mostly-Hindi tweet,
# 2026-10-24). Then the text decides: enough non-Latin letters = foreign. [REH]
NON_LATIN_SHARE = 0.3
MIN_LETTERS = 12
SCRIPT_GUESS = "xx"  # "some non-target language"; only used for the needs_translation check
_OEMBED_TWEET_RE = re.compile(r'<p lang="(?P<lang>[\w-]+)"[^>]*>(?P<body>.*?)</p>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")

TweetText = tuple[Any, Any]  # (language code, text) as reported by a lookup
_UNKNOWN: TweetText = (None, None)


def parse_target(raw: Any) -> str | None:
    """Return a valid 2-letter target code, or None to disable translation."""
    value = str(raw if raw is not None else DEFAULT_TARGET_LANG).strip().lower()
    return value if _TARGET_RE.match(value) else None


def tweet_id(fix: EmbedFix) -> str | None:
    """Tweet id of a plain (no language suffix) twitter fix, else None."""
    if fix.site != "twitter":
        return None
    match = _PLAIN_TWEET_RE.match(fix.rewritten)
    return match["id"] if match else None


def needs_translation(lang: Any, target: str) -> bool:
    """True when *lang* is a real language that differs from *target*."""
    if not isinstance(lang, str) or not lang:
        return False
    code = lang.strip().lower()
    return code not in NON_LANGUAGE_CODES and code.split("-")[0] != target


def guess_from_script(text: Any) -> str | None:
    """SCRIPT_GUESS when a real share of the letters are non-Latin, else None (unknown)."""
    letters = [ch for ch in str(text or "") if ch.isalpha()]
    if len(letters) < MIN_LETTERS:
        return None
    non_latin = sum(1 for ch in letters if ord(ch) > 0x24F)  # beyond Latin Extended-B
    return SCRIPT_GUESS if non_latin / len(letters) >= NON_LATIN_SHARE else None


async def _get_json(session: aiohttp.ClientSession, url: str, tid: str, **kwargs: Any) -> tuple[int | None, Any]:
    """(HTTP status, JSON body); the status is None when the request itself failed."""
    try:
        async with session.get(url, **kwargs) as resp:
            if resp.status == 200:
                return 200, await resp.json(content_type=None)
            logger.debug(f"embed_fix.translate.api_status | url={url} tweet={tid} status={resp.status}")
            return resp.status, None
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        logger.debug(f"embed_fix.translate.api_error | url={url} tweet={tid} error={type(exc).__name__}: {exc}")
        return None, None


async def _oembed_tweet(session: aiohttp.ClientSession, tid: str) -> TweetText | None:
    """Language and text from X's oEmbed; None when it cannot say, so FxTwitter must."""
    params = {"url": f"https://x.com/i/status/{tid}", "omit_script": "1", "dnt": "1"}
    status, payload = await _get_json(session, OEMBED_API, tid, params=params, timeout=aiohttp.ClientTimeout(total=OEMBED_TIMEOUT_S))
    if status == 404:  # no such tweet; FxTwitter would only repeat that, slowly
        return _UNKNOWN
    markup = payload.get("html") if isinstance(payload, Mapping) else None
    match = _OEMBED_TWEET_RE.search(markup) if isinstance(markup, str) else None
    return (match["lang"], html.unescape(_TAG_RE.sub(" ", match["body"]))) if match else None


async def _fxtwitter_tweet(session: aiohttp.ClientSession, tid: str) -> TweetText:
    """Language and text from the FxTwitter API."""
    _, payload = await _get_json(session, TWEET_API.format(tweet_id=tid), tid)
    tweet = payload.get("tweet") if isinstance(payload, Mapping) else None
    return (tweet.get("lang"), tweet.get("text")) if isinstance(tweet, Mapping) else _UNKNOWN


async def fetch_lang(session: aiohttp.ClientSession, tid: str) -> str | None:
    """Return the tweet's language code (or a script guess); None when unknown."""
    lang, text = await _oembed_tweet(session, tid) or await _fxtwitter_tweet(session, tid)
    if isinstance(lang, str) and lang.strip() and lang.strip().lower() not in NON_LANGUAGE_CODES:
        return lang
    return guess_from_script(text) or lang


async def apply(fixes: list[EmbedFix], target: str | None) -> list[EmbedFix]:
    """Append ``/<target>`` to plain tweet links whose language is not *target*."""
    candidates = {i: tid for i, fix in enumerate(fixes) if target and (tid := tweet_id(fix))}
    if not candidates:
        return fixes
    timeout = aiohttp.ClientTimeout(total=TRANSLATE_TIMEOUT_S)
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": _USER_AGENT}) as session:
        langs = await asyncio.gather(*(fetch_lang(session, tid) for tid in candidates.values()))
    result = list(fixes)
    for index, lang in zip(candidates, langs, strict=True):
        if needs_translation(lang, target):
            result[index] = dataclasses.replace(fixes[index], rewritten=f"{fixes[index].rewritten}/{target}")
            logger.debug(f"embed_fix.translate | tweet={candidates[index]} lang={lang} target={target}")
    return result
