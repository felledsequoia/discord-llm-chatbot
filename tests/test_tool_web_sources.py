"""Keyless search fallbacks: DDG, then Wikipedia with Google News, then camofox Google [REH][IV]."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from json import dumps
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from bot.search.types import SearchResult
from bot.tools import ToolContext
from bot.tools.builtins import web_sources as src
from bot.tools.registry import execute_tool

RSS = """<?xml version="1.0"?><rss><channel><title>"q" - Google News</title>
<item><title>New offer brings together Nintendo Switch 2 and Super Mario Galaxy 2 - Nintendo</title>
<link>https://news.google.com/rss/articles/abc?oc=5</link>
<pubDate>Mon, 06 Apr 2026 07:00:00 GMT</pubDate><source url="https://www.nintendo.com">Nintendo</source></item>
<item><title><![CDATA[Galaxy 2 review &amp; more]]></title><link>https://news.google.com/rss/articles/def</link>
<pubDate>garbage</pubDate><source url="https://x.example">IGN</source></item>
</channel></rss>"""

GOTO = "https://www.google.com/goto?url="
ROWS = [
    {"title": "Python Release Python 3.14.0", "url": GOTO + "CAEScwHE", "site": "https://www.python.org › downloads › python-3140", "snippet": "7 Oct 2025 — Python 3.14.0 is the\nnewest major release"},
    {"title": "Python 3.14 – What you need to know", "url": GOTO + "CAESkAEB", "site": "7 comments · 1 year ago", "snippet": ""},
    {"title": "", "url": GOTO + "CAESnone", "site": "https://a.example", "snippet": "no title"},
    {"title": "No link", "url": "", "site": "https://b.example", "snippet": "x"},
]
CAPTCHA = {"url": "https://www.google.com/sorry/index?continue=x", "rows": []}


def test_parse_news_rss_dates_sources_and_cdata():
    items = src.parse_news_rss(RSS, 5)
    assert items[0].title == "New offer brings together Nintendo Switch 2 and Super Mario Galaxy 2"
    assert items[0].source == "Nintendo" and items[0].published == datetime(2026, 4, 6, 7, tzinfo=UTC)
    assert items[1].title == "Galaxy 2 review & more" and items[1].published is None
    assert "Nintendo, published 06 Apr 2026" in src.render_news(items)


# -- Google through the browser -------------------------------------------------


class _Browser:
    """Stands in for camofox: serves ``pages`` one read at a time and records every call."""

    def __init__(self, *pages, status=200):
        self.pages, self.status, self.calls = list(pages), status, []

    def _reply(self, body):
        return SimpleNamespace(status_code=self.status, json=lambda: body)

    async def post(self, url, json, headers):
        self.calls.append((url, json, headers))
        if url.endswith("/tabs"):
            return self._reply({"tabId": "t1"})
        page = self.pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return self._reply({"ok": True, "result": page if page is None else dumps(page)})

    async def delete(self, url, params, headers):
        self.calls.append((url, params, headers))


@pytest.fixture
def google(monkeypatch):
    """Ask Google with a browser that shows the given pages; no pauses and no captcha rest left over."""
    monkeypatch.setattr(src, "GOOGLE_CHECK_S", 0)
    monkeypatch.setattr(src, "_google_rests_until", 0.0)

    async def ask(browser):
        monkeypatch.setattr(src, "get_search_client", AsyncMock(return_value=browser))
        return await src.camofox_google("python 3.14", 5, {"CAMOFOX_ACCESS_KEY": "k", "CAMOFOX_URL": "http://cf:9377/"})

    return ask


async def test_google_results_keep_wrapped_links_and_name_the_site(google):
    browser = _Browser({"url": "https://www.google.com/search?q=x", "rows": ROWS})
    results = await google(browser)
    assert [(r.title, r.url) for r in results] == [
        ("Python Release Python 3.14.0 (python.org)", GOTO + "CAEScwHE"),
        ("Python 3.14 – What you need to know", GOTO + "CAESkAEB"),
    ]
    assert src.google_results(ROWS, 1) == results[:1]
    assert results[0].snippet == "7 Oct 2025 — Python 3.14.0 is the newest major release" and results[1].snippet is None
    opened, read, closed = browser.calls
    assert opened[0] == "http://cf:9377/tabs" and "q=python+3.14" in opened[1]["url"] and "udm=14" in opened[1]["url"]
    assert opened[1]["sessionKey"] == "search" and read[0].endswith("/tabs/t1/evaluate") and closed[0].endswith("/tabs/t1")
    assert all(headers == {"Authorization": "Bearer k"} for *_, headers in browser.calls)


async def test_google_skipped_without_key(monkeypatch):
    client = AsyncMock()
    monkeypatch.setattr(src, "get_search_client", client)
    assert await src.camofox_google("q", 5, {}) == []
    client.assert_not_awaited()


@pytest.mark.parametrize("blank", [{"url": "https://www.google.com/search?q=x", "rows": []}, None])
async def test_google_page_is_read_again_while_google_checks_the_browser(google, blank):
    assert len(await google(_Browser(blank, {"url": "https://www.google.com/search?q=x", "rows": ROWS}))) == 2


async def test_google_is_left_alone_after_a_captcha(google, monkeypatch):
    assert await google(_Browser({"url": "https://www.google.com/search?q=x", "rows": []}, CAPTCHA)) == []
    refused = _Browser({"url": "x", "rows": ROWS})
    assert await google(refused) == [] and refused.calls == []
    monkeypatch.setattr(src, "_google_rests_until", src.time.monotonic() - 1)
    assert len(await google(_Browser({"url": "x", "rows": ROWS}))) == 2


async def test_google_is_given_up_after_a_while_and_its_tab_closed(google, monkeypatch):
    monkeypatch.setattr(src, "GOOGLE_MAX_S", 0.01)
    monkeypatch.setattr(src, "GOOGLE_CHECK_S", 5)
    stuck = _Browser(None, {"url": "x", "rows": ROWS})
    assert await google(stuck) == [] and stuck.calls[-1][0].endswith("/tabs/t1") and len(stuck.pages) == 1


async def test_google_failure_gives_nothing_and_still_closes_the_tab(google):
    broken = _Browser(httpx.ReadTimeout("slow"))
    assert await google(broken) == [] and broken.calls[-1][0].endswith("/tabs/t1") and len(broken.calls) == 3
    down = _Browser(status=503)
    assert await google(down) == [] and len(down.calls) == 1


# -- web_search chain ---------------------------------------------------------


def _patch_sources(monkeypatch, ddg=(), google=(), news=(), wiki=()):
    from bot.tools.builtins import web

    order = []

    def track(name, value):
        async def run(*a, **k):
            order.append(name)
            return list(value)

        return run

    monkeypatch.setattr(web, "_ddg", track("ddg", ddg))
    monkeypatch.setattr(src, "camofox_google", track("google", google))
    monkeypatch.setattr(web, "_news_results", track("news", news))
    monkeypatch.setattr(src, "wikipedia_search", track("wiki", wiki))
    return order


R = SearchResult(title="Hit", url="https://example.com", snippet="snip")
NEWS_HIT = SearchResult(title="Headline", url="https://news.google.com/rss/articles/a", snippet="IGN, published 06 Apr 2026")
WIKI_HIT = SearchResult(title="Article (Wikipedia)", url="https://en.wikipedia.org/wiki/Article", snippet="facts")


async def test_ddg_results_used_first(monkeypatch):
    order = _patch_sources(monkeypatch, ddg=[R], wiki=[R])
    result = await execute_tool("web_search", {"query": "q"}, ToolContext(config={}))
    assert order == ["ddg"] and "web search (duckduckgo)" in result.content


async def test_refused_ddg_is_answered_by_wikipedia_and_news_without_google(monkeypatch):
    order = _patch_sources(monkeypatch, google=[R], news=[NEWS_HIT], wiki=[WIKI_HIT])
    result = await execute_tool("web_search", {"query": "q"}, ToolContext(config={}))
    assert sorted(order) == ["ddg", "news", "wiki"]
    assert "web search (wikipedia and google news)" in result.content
    assert result.content.index("1. Article") < result.content.index("2. Headline")


@pytest.mark.parametrize(("found", "source"), [({"wiki": [WIKI_HIT]}, "wikipedia"), ({"news": [NEWS_HIT]}, "google news")])
async def test_one_source_with_results_is_enough(monkeypatch, found, source):
    order = _patch_sources(monkeypatch, google=[R], **found)
    result = await execute_tool("web_search", {"query": "q"}, ToolContext(config={}))
    assert "google" not in order and f"web search ({source})" in result.content


async def test_wikipedia_and_news_are_asked_at_the_same_time(monkeypatch):
    from bot.tools.builtins import web

    _patch_sources(monkeypatch)
    both = asyncio.Barrier(2)

    async def meet(*_a):
        async with asyncio.timeout(1):
            await both.wait()
        return [R]

    monkeypatch.setattr(src, "wikipedia_search", meet)
    monkeypatch.setattr(web, "_news_results", meet)
    result = await execute_tool("web_search", {"query": "q"}, ToolContext(config={}))
    assert result.ok and "web search (wikipedia and google news)" in result.content


async def test_google_is_asked_last_when_nobody_else_has_anything(monkeypatch):
    order = _patch_sources(monkeypatch, google=[R])
    result = await execute_tool("web_search", {"query": "q"}, ToolContext(config={}))
    assert order[0] == "ddg" and order[-1] == "google" and len(order) == 4
    assert "web search (google)" in result.content and "Hit -- https://example.com" in result.content


async def test_all_sources_empty_says_so(monkeypatch):
    _patch_sources(monkeypatch)
    result = await execute_tool("web_search", {"query": "q"}, ToolContext(config={}))
    assert result.ok and "from any search source" in result.content


# -- search_news / lookup_wikipedia --------------------------------------------


async def test_search_news_uses_google_news_first(monkeypatch):
    items = src.parse_news_rss(RSS, 5)
    gnews = AsyncMock(return_value=items)
    guardian = AsyncMock()
    monkeypatch.setattr(src, "google_news", gnews)
    monkeypatch.setattr("bot.news.headlines.fetch_headlines", guardian)
    result = await execute_tool("search_news", {"topic": "galaxy 2 switch 2", "days": 3}, ToolContext(config={}))
    assert "published 06 Apr 2026" in result.content
    assert gnews.await_args.kwargs["days"] == 3
    guardian.assert_not_awaited()


async def test_search_news_widens_window_then_falls_back_to_guardian(monkeypatch):
    gnews = AsyncMock(return_value=[])
    monkeypatch.setattr(src, "google_news", gnews)
    monkeypatch.setattr("bot.news.headlines.fetch_headlines", AsyncMock(return_value=[]))
    result = await execute_tool("search_news", {"topic": "obscure"}, ToolContext(config={}))
    assert gnews.await_count == 2 and gnews.await_args_list[1].kwargs.get("days") is None
    assert "No news articles found" in result.content


async def test_lookup_wikipedia(monkeypatch):
    article = src.WikiArticle(title="Super Mario Galaxy 2", url="https://en.wikipedia.org/wiki/SMG2", text="A 2010 game.")
    fetch = AsyncMock(return_value=article)
    monkeypatch.setattr(src, "wikipedia_article", fetch)
    result = await execute_tool("lookup_wikipedia", {"topic": "smg2", "full": True}, ToolContext(config={}))
    assert result.ok and "Super Mario Galaxy 2\nA 2010 game." in result.content
    assert fetch.await_args.kwargs["full"] is True
    monkeypatch.setattr(src, "wikipedia_article", AsyncMock(return_value=None))
    assert "No Wikipedia article" in (await execute_tool("lookup_wikipedia", {"topic": "zzz"}, ToolContext(config={}))).content
