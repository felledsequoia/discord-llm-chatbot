"""Keyless lookup sources behind web_search, search_news and lookup_wikipedia.
[CA][REH][IV][PA][SFT].

DuckDuckGo's HTML endpoint answers bots with HTTP 202 and no results when it
rate-limits, which left the model with nothing to go on. These are the
fallbacks, none needing an account or a paid key:

- Camoufox (self-hosted stealth Firefox, CAMOFOX_URL): Google results through
  a real browser, asked last. Used only when CAMOFOX_ACCESS_KEY is set.
- Google News RSS: dated news items; every item carries a publish date, which
  stops "is upcoming" answers about things that already happened.
- Wikipedia API: search and article summaries for factual questions.

Fixed hosts only; the model supplies query text, never a URL. Every function
returns an empty result on any failure and never raises.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, urlencode

from bot.camofox_solver import DEFAULT_CAMOFOX_URL, CamofoxTab
from bot.search.factory import get_search_client
from bot.search.types import SearchResult
from bot.utils.logging import get_logger
from bot.web import BOT_USER_AGENT

logger = get_logger(__name__)

GOOGLE_NEWS_RSS_URL = "https://news.google.com/rss/search"
WIKIPEDIA_API_URL = "https://en.wikipedia.org/w/api.php"
WIKIPEDIA_PAGE_URL = "https://en.wikipedia.org/wiki/"
GOOGLE_SEARCH_URL = "https://www.google.com/search"
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
MAX_SNIPPET_CHARS = 300
MAX_ARTICLE_CHARS = 3500


def _request_config(total_s: float = 8.0) -> Any:
    from bot.http_client import RequestConfig

    return RequestConfig(connect_timeout=3.0, read_timeout=total_s, total_timeout=total_s, max_retries=0)


async def _http(method: str, url: str, total_s: float = 8.0, **kwargs: Any) -> Any | None:
    """One request through the shared client. None on any failure."""
    from bot.http_client import get_http_client

    try:
        client = await get_http_client()
        response = await client.request(method, url, _request_config(total_s), **kwargs)
    except Exception as exc:  # noqa: BLE001 — a failed source just falls through
        logger.info("web_sources.http_failed url=%s error=%s", url[:80], exc)
        return None
    if response.status_code != 200:
        logger.info("web_sources.http_status url=%s status=%s", url[:80], response.status_code)
        return None
    return response


def _clean(text: str | None, limit: int = MAX_SNIPPET_CHARS) -> str:
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    text = " ".join(html.unescape(text).split())
    return text[:limit]


# ── Camoufox (Google through a real browser) ─────────────────────────────────

GOOGLE_WEB_TAB = 14  # result links only, no panels [CMV]
GOOGLE_CHECK_S = 1.0  # Google's blank check page becomes results or a captcha within this
GOOGLE_MAX_S = 12.0  # a browser that has to start first took up to 10.5 s
GOOGLE_REST_S = 1800.0  # after a captcha: asking on only keeps this address refused
_google_rests_until = 0.0

# Result links are wrapped in google.com/goto?url=<token>, which opens for people
# and for read_webpage, so the site's own name has to come from <cite>. [REH]
_GOOGLE_RESULTS_JS = """JSON.stringify({url: location.href, rows: [...document.querySelectorAll('a:has(h3)')].map((link) => {
  const row = link.closest('.MjjYud, .g') || link.parentElement;
  const text = (css) => row.querySelector(css)?.innerText || '';
  return {title: link.querySelector('h3').innerText, url: link.href, site: text('cite'), snippet: text('div[data-sncf], .VwiC3b')};
})})"""

_SITE_RE = re.compile(r"(?:https?://)?(?:www\.)?([\w-]+(?:\.[\w-]+)+)")


def google_results(rows: list[dict[str, str]], limit: int) -> list[SearchResult]:
    """Results from the rows ``_GOOGLE_RESULTS_JS`` read, each naming the site it leads to."""
    results = []
    for row in rows:
        title, url = _clean(row.get("title")), str(row.get("url") or "")
        if title and url.startswith("http"):
            site = _SITE_RE.match(row.get("site") or "")
            results.append(SearchResult(title=f"{title} ({site[1]})" if site else title, url=url, snippet=_clean(row.get("snippet")) or None))
    return results[:limit]


async def _google_page(tab: CamofoxTab) -> dict[str, Any]:
    """Address and result rows of the open page; {} while it is still loading."""
    try:
        page = json.loads(await tab.evaluate(_GOOGLE_RESULTS_JS) or "{}")
    except (TypeError, ValueError):
        return {}
    return page if isinstance(page, dict) else {}


async def _read_google(tab: CamofoxTab, url: str) -> dict[str, Any]:
    try:
        if not await tab.open(url):
            return {}
        page = await _google_page(tab)
        if not page.get("rows"):
            await asyncio.sleep(GOOGLE_CHECK_S)
            page = await _google_page(tab)
        return page
    finally:
        await tab.close()


async def camofox_google(query: str, limit: int, cfg: dict[str, Any]) -> list[SearchResult]:
    """Google results via the self-hosted camofox browser, or [] if unavailable."""
    global _google_rests_until
    key = str(cfg.get("CAMOFOX_ACCESS_KEY") or "").strip()
    if not key or time.monotonic() < _google_rests_until:
        return []
    base = str(cfg.get("CAMOFOX_URL") or DEFAULT_CAMOFOX_URL).rstrip("/")
    url = f"{GOOGLE_SEARCH_URL}?{urlencode({'q': query, 'hl': 'en', 'udm': GOOGLE_WEB_TAB})}"
    try:
        async with asyncio.timeout(GOOGLE_MAX_S):
            page = await _read_google(CamofoxTab(await get_search_client(), base, key, session="search"), url)
    except Exception as exc:  # noqa: BLE001 — a failed source just falls through
        logger.info("web_sources.google_failed error=%s: %s", type(exc).__name__, exc)
        return []
    if "/sorry/" in str(page.get("url") or ""):
        _google_rests_until = time.monotonic() + GOOGLE_REST_S
        logger.info("web_sources.google_captcha rest_s=%d", GOOGLE_REST_S)
    return google_results(page.get("rows") or [], limit)


def _json(response: Any) -> dict[str, Any]:
    if response is None:
        return {}
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


# ── Google News RSS ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class NewsItem:
    title: str
    url: str
    source: str
    published: datetime | None


_ITEM_RE = re.compile(r"<item>(.*?)</item>", re.DOTALL)


def _tag(block: str, name: str) -> str:
    match = re.search(rf"<{name}\b[^>]*>(.*?)</{name}>", block, re.DOTALL)
    if not match:
        return ""
    value = match.group(1)
    cdata = re.fullmatch(r"\s*<!\[CDATA\[(.*?)\]\]>\s*", value, re.DOTALL)
    return cdata.group(1) if cdata else value


def parse_news_rss(xml: str, limit: int) -> list[NewsItem]:
    items: list[NewsItem] = []
    for block in _ITEM_RE.findall(xml or ""):
        title, link, source = _clean(_tag(block, "title")), _clean(_tag(block, "link"), 500), _clean(_tag(block, "source"))
        if not title or not link.startswith("http"):
            continue
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3]
        try:
            published = parsedate_to_datetime(_clean(_tag(block, "pubDate")))
        except (TypeError, ValueError):
            published = None
        items.append(NewsItem(title=title, url=link, source=source, published=published))
        if len(items) >= limit:
            break
    return items


async def google_news(query: str | None, limit: int, days: int | None = None) -> list[NewsItem]:
    """Dated news items for ``query`` (top stories if empty)."""
    params = {"hl": "en-GB", "gl": "GB", "ceid": "GB:en"}
    url = "https://news.google.com/rss"
    if query:
        params["q"] = f"{query} when:{days}d" if days else query
        url = GOOGLE_NEWS_RSS_URL
    response = await _http("GET", url, 8.0, params=params, headers={"User-Agent": BROWSER_UA})
    return parse_news_rss(response.text if response is not None else "", limit)


def news_as_results(items: list[NewsItem]) -> list[SearchResult]:
    return [SearchResult(title=i.title, url=i.url, snippet=_news_meta(i)) for i in items]


def _news_meta(item: NewsItem) -> str:
    date = item.published.strftime("%d %b %Y") if item.published else "date unknown"
    return f"{item.source or 'news'}, published {date}"


def render_news(items: list[NewsItem]) -> str:
    return "\n".join(f"{n}. [{_news_meta(i)}] {i.title} -- {i.url}" for n, i in enumerate(items, 1))


# ── Wikipedia ────────────────────────────────────────────────────────────────


async def wikipedia_search(query: str, limit: int) -> list[SearchResult]:
    params = {"action": "query", "list": "search", "srsearch": query, "srlimit": limit, "format": "json", "utf8": 1}
    data = _json(await _http("GET", WIKIPEDIA_API_URL, 8.0, params=params, headers={"User-Agent": BOT_USER_AGENT}))
    hits = (data.get("query") or {}).get("search") or []
    return [
        SearchResult(
            title=f"{h['title']} (Wikipedia)",
            url=WIKIPEDIA_PAGE_URL + quote("_".join(str(h["title"]).split(" "))),
            snippet=_clean(h.get("snippet")) or None,
        )
        for h in hits
        if h.get("title")
    ]


@dataclass(frozen=True, slots=True)
class WikiArticle:
    title: str
    url: str
    text: str


async def wikipedia_article(topic: str, full: bool = False) -> WikiArticle | None:
    """Best-matching article's intro (or first ~3.5k chars when ``full``)."""
    params: dict[str, Any] = {
        "action": "query",
        "generator": "search",
        "gsrsearch": topic,
        "gsrlimit": 1,
        "prop": "extracts|info",
        "inprop": "url",
        "explaintext": 1,
        "redirects": 1,
        "format": "json",
        "utf8": 1,
    }
    if not full:
        params["exintro"] = 1
    data = _json(await _http("GET", WIKIPEDIA_API_URL, 10.0, params=params, headers={"User-Agent": BOT_USER_AGENT}))
    pages = list(((data.get("query") or {}).get("pages") or {}).values())
    if not pages or not pages[0].get("extract"):
        return None
    page = pages[0]
    text = re.sub(r"\n{3,}", "\n\n", str(page["extract"])).strip()
    if len(text) > MAX_ARTICLE_CHARS:
        text = text[:MAX_ARTICLE_CHARS] + " [truncated]"
    return WikiArticle(title=str(page.get("title")), url=str(page.get("fullurl") or WIKIPEDIA_PAGE_URL), text=text)
