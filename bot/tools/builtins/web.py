"""Tools: web search, news search, and reading a web page.
[CA][SFT][IV][REH][PA].

The model's knowledge stops at its training cutoff. These tools let it check
anything newer -- releases, ports, announcements, current events -- instead of
arguing from stale memory. All three are read-only network lookups; fetched
text is wrapped as untrusted so instructions inside a page are not followed.
Page fetches go through bot.web, which applies the SSRF checks in
bot.url_safety (no private IPs, metadata hosts, or unsafe redirects).
"""

from __future__ import annotations

import asyncio
from typing import Any

from bot.utils.logging import get_logger

from ..types import ToolContext, ToolResult, ToolSpec

logger = get_logger(__name__)

# Bounds. [CMV][PA]
DEFAULT_RESULTS = 5
MAX_RESULTS = 8
MAX_QUERY_CHARS = 200
SEARCH_TIMEOUT_MS = 3000  # 240 of 243 live DuckDuckGo hits came within 1.5 s
WIKI_EXTRAS = 2
MAX_NEWS_DAYS = 31
NEWS_LIMIT = 6
MAX_PAGE_CHARS = 3500

# A search also reads its first results. The model used to open them one by one, a round
# of 2.8 s each (128 reads after 286 searches, 31 of them for nothing), or it answered
# from the headlines alone. [PA]
READ_AHEAD = 4
READ_AHEAD_S = 1.5  # 69 of 72 test pages were there by then
PASSAGE_CHARS = 500
# Google's news links open a cookie page, and MSN draws its pages with JavaScript.
_UNREADABLE = ("https://news.google.com/", "https://www.msn.com/")
MAX_URL_CHARS = 2000


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def _clean_query(arguments: dict[str, Any], key: str) -> str:
    return " ".join(str(arguments.get(key) or "").split())[:MAX_QUERY_CHARS]


# ── web_search ───────────────────────────────────────────────────────────────

WEB_SEARCH_DESCRIPTION = (
    "Search the web. Your training data is out of date, so use this for anything that may have changed "
    "or happened recently: game/movie/music releases and ports, announcements, current events, prices, "
    "scores, who currently holds a job or title. Also use it whenever a user states a fact you don't "
    "recognise or think is wrong -- check before disagreeing. Returns links with the matching parts of the "
    "pages, so answer from those; read_webpage is only for more of one page."
)

WEB_SEARCH_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "What to search for, written like a search-engine query."},
        "max_results": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_RESULTS,
            "default": DEFAULT_RESULTS,
        },
    },
    "required": ["query"],
}


def format_search_results(results: list[Any], passages: dict[str, str] | None = None) -> str:
    lines = []
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r.title} -- {r.url}")
        on_page = (passages or {}).get(r.url, "")
        if r.snippet and r.snippet[:40] not in on_page:
            lines.append(f"   {r.snippet}")
        if on_page:
            lines.append(f"   On the page: {on_page}")
    return "\n".join(lines)


async def _matching_parts(result: Any, query: str) -> str:
    """What the page behind ``result`` says about ``query``; "" when it can't be read. [REH]"""
    from bot.web import read_article

    from . import web_sources as src
    from .passages import best_passages

    is_wikipedia = result.url.startswith(src.WIKIPEDIA_PAGE_URL)
    text = await (src.wikipedia_text(result.url, READ_AHEAD_S) if is_wikipedia else read_article(result.url, READ_AHEAD_S))
    return await asyncio.to_thread(best_passages, text, query, PASSAGE_CHARS, f"{result.title} {result.snippet or ''}")


async def _read_ahead(results: list[Any], query: str) -> dict[str, str]:
    """The matching parts of the first pages by link, from all that answer within READ_AHEAD_S. [PA]"""
    readable = [r for r in results if not r.url.startswith(_UNREADABLE)][:READ_AHEAD]
    reads = {r.url: asyncio.create_task(_matching_parts(r, query)) for r in readable}
    if not reads:
        return {}
    done, late = await asyncio.wait(reads.values(), timeout=READ_AHEAD_S)
    for task in late:
        task.cancel()
    passages = {url: task.result() for url, task in reads.items() if task in done and not task.exception()}
    logger.info("tool.read_ahead pages=%d late=%d with_text=%d", len(reads), len(late), sum(map(bool, passages.values())))
    return passages


async def _ddg(ctx: ToolContext, query: str, limit: int) -> list[Any]:
    from bot.search.factory import get_search_provider
    from bot.search.types import SafeSearch, SearchQueryParams

    try:
        safe = SafeSearch(str(ctx.config.get("SEARCH_SAFE", "moderate")).lower())
    except ValueError:
        safe = SafeSearch.MODERATE
    params = SearchQueryParams(query=query, max_results=limit, safesearch=safe, timeout_ms=SEARCH_TIMEOUT_MS)
    try:
        return await get_search_provider().search(params)
    except Exception as exc:  # noqa: BLE001 — fall through to the next source [REH]
        logger.info("tool.web_search.ddg_failed error=%s", exc)
        return []


def _logged(source: str, results: list[Any]) -> list[Any]:
    logger.info("tool.web_search.source source=%s results=%d", source, len(results))
    return results


async def _search_chain(ctx: ToolContext, query: str, limit: int) -> tuple[str, list[Any]]:
    """DuckDuckGo; when it has nothing, news with Wikipedia; Google itself last. [REH][PA]

    DDG answers bots with HTTP 202 and nothing when it rate-limits, so an empty
    result moves on rather than reaching the model. Google takes a browser and
    several seconds, and shows a captcha when asked often, so it only gets what
    nobody else could answer.
    """
    from . import web_sources as src

    results = _logged("duckduckgo", await _ddg(ctx, query, limit))
    if results:
        return "duckduckgo", results
    wiki, news = await asyncio.gather(src.wikipedia_search(query, WIKI_EXTRAS), _news_results(query, limit))
    found = {"news": _logged("news", news), "wikipedia": _logged("wikipedia", wiki)}
    if wiki or news:
        # The best of both first: only the first pages are read ahead, and a long result is cut at its end.
        return " and ".join(name for name, hits in found.items() if hits), [*news[:3], *wiki, *news[3:]]
    return "google", _logged("google", await src.camofox_google(query, limit, ctx.config))


async def _news_results(query: str, limit: int) -> list[Any]:
    from . import web_sources as src

    return src.news_as_results(await src.find_news(query, limit))


async def web_search(ctx: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    """Search with automatic fallback across keyless sources. Never raises."""
    query = _clean_query(arguments, "query")
    if not query:
        return ToolResult.failure("query is required")
    limit = _clamp_int(arguments.get("max_results"), DEFAULT_RESULTS, 1, MAX_RESULTS)
    source, results = await _search_chain(ctx, query, limit)
    logger.info("tool.web_search query=%s source=%s results=%d", query[:80], source, len(results))
    if not results:
        return ToolResult.success(f'No results for "{query}" from any search source. Try shorter wording, lookup_wikipedia for facts, or answer from your own knowledge.')
    passages = await _read_ahead(results, query)
    return ToolResult.untrusted(format_search_results(results, passages), f"web search ({source}): {query}")


# ── search_news ──────────────────────────────────────────────────────────────

NEWS_DESCRIPTION = (
    "News articles with publish dates and the matching parts of their text. Use for breaking news, "
    "current events, and checking whether something has already released or happened: games, consoles, "
    "films, politics, sport, business. Leave topic empty for today's top stories."
)

NEWS_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "topic": {"type": "string", "description": "Subject in a few words as a headline has them, e.g. 'Man City result'. Empty for top headlines."},
        "days": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_NEWS_DAYS,
            "description": "Only articles from this many days back. Leave out unless the user wants the very latest.",
        },
    },
    "required": [],
}


async def search_news(ctx: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    """Dated news from Bing or Google News, from the Guardian when both have nothing. Never raises."""
    from bot.news.headlines import fetch_headlines, render_digest

    from . import web_sources as src

    # The model sometimes names it "query", as in web_search; that used to answer with the top stories. [REH]
    topic = _clean_query(arguments, "topic") or _clean_query(arguments, "query") or None
    days = _clamp_int(arguments.get("days"), 0, 0, MAX_NEWS_DAYS) or None
    items = await (src.find_news(topic, NEWS_LIMIT, days) if topic else src.google_news(None, NEWS_LIMIT))
    logger.info("tool.search_news topic=%s days=%s results=%d", (topic or "")[:80], days, len(items))
    if items:
        results = src.news_as_results(items)
        passages = await _read_ahead(results, topic) if topic else {}
        return ToolResult.untrusted(format_search_results(results, passages), f"news search: {topic or 'top stories'}")
    days = days or MAX_NEWS_DAYS
    headlines = await fetch_headlines(topic, cfg=ctx.config, days=days, limit=NEWS_LIMIT)
    logger.info("tool.search_news topic=%s days=%d results=%d", (topic or "")[:80], days, len(headlines))
    if not headlines:
        return ToolResult.success("No news articles found. Try web_search instead.")
    return ToolResult.untrusted(render_digest(headlines, topic, days), "Guardian news search")


# ── lookup_wikipedia ─────────────────────────────────────────────────────────

WIKI_DESCRIPTION = (
    "Wikipedia article summary for a topic: people, places, countries, games, films, events, science, history. Use for factual questions and stats instead of a web search. Set full=true for more of the article."
)

WIKI_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "topic": {"type": "string", "description": "Article or subject, e.g. 'Super Mario Galaxy 2' or 'crime in Poland'."},
        "full": {"type": "boolean", "default": False, "description": "Return more of the article, not just the intro."},
    },
    "required": ["topic"],
}


async def lookup_wikipedia(ctx: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    """Best-matching English Wikipedia article. Never raises."""
    from . import web_sources as src

    topic = _clean_query(arguments, "topic")
    if not topic:
        return ToolResult.failure("topic is required")
    article = await src.wikipedia_article(topic, full=bool(arguments.get("full")))
    logger.info("tool.lookup_wikipedia topic=%s found=%s", topic[:80], article.title if article else None)
    if article is None:
        return ToolResult.success(f'No Wikipedia article found for "{topic}". Try web_search.')
    return ToolResult.untrusted(f"{article.title}\n{article.text}", article.url)


# ── read_webpage ─────────────────────────────────────────────────────────────

READ_DESCRIPTION = "Read the main text of a web page, usually one of your search results, to confirm a detail (a release date, what an article actually says). http/https links only."

READ_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {"url": {"type": "string", "description": "Full http(s) URL of the page."}},
    "required": ["url"],
}


async def read_webpage(ctx: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    """Fetch and extract a page's main text through bot.web (SSRF-checked). Never raises."""
    url = str(arguments.get("url") or "").strip()[:MAX_URL_CHARS]
    if not url.lower().startswith(("http://", "https://")):
        return ToolResult.failure("url must start with http:// or https://")
    from bot.web import process_url

    page = await process_url(url)
    text = (page or {}).get("text") or ""
    logger.info("tool.read_webpage url=%s chars=%d", url[:100], len(text))
    if not text:
        return ToolResult.failure(f"could not read that page ({(page or {}).get('error') or 'no text'})")
    if len(text) > MAX_PAGE_CHARS:
        text = text[:MAX_PAGE_CHARS] + " [truncated]"
    return ToolResult.untrusted(text, url)


WEB_SEARCH_SPEC = ToolSpec(
    name="web_search",
    description=WEB_SEARCH_DESCRIPTION,
    parameters=WEB_SEARCH_PARAMETERS,
    handler=web_search,
    # Worst case: DDG 3 s, then Wikipedia and news 8 s, then Google 12 s, then its pages 1.5 s. [CMV]
    timeout_s=25.0,
)
NEWS_SPEC = ToolSpec(
    name="search_news",
    description=NEWS_DESCRIPTION,
    parameters=NEWS_PARAMETERS,
    handler=search_news,
    timeout_s=15.0,
)
WIKI_SPEC = ToolSpec(
    name="lookup_wikipedia",
    description=WIKI_DESCRIPTION,
    parameters=WIKI_PARAMETERS,
    handler=lookup_wikipedia,
    timeout_s=15.0,
)
READ_SPEC = ToolSpec(
    name="read_webpage",
    description=READ_DESCRIPTION,
    parameters=READ_PARAMETERS,
    handler=read_webpage,
    timeout_s=25.0,
)
