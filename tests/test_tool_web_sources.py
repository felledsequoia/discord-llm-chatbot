"""Keyless search fallbacks: DDG, then Wikipedia with the news, then camofox Google [REH][IV]."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from json import dumps
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import quote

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
    assert src.news_as_results(items)[0].title.endswith("Super Mario Galaxy 2 (Nintendo, published 06 Apr 2026)")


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

    monkeypatch.setattr("bot.web.read_article", AsyncMock(return_value=""))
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
    assert "web search (news and wikipedia)" in result.content
    assert result.content.index("1. Headline") < result.content.index("2. Article")


@pytest.mark.parametrize(("found", "source"), [({"wiki": [WIKI_HIT]}, "wikipedia"), ({"news": [NEWS_HIT]}, "news")])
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
    assert result.ok and "web search (news and wikipedia)" in result.content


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


def _bing_item(title, day, summary="", link="https://paper.example/story"):
    wrapped = f"http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;aid=&amp;url={quote(link, safe='')}&amp;c=123"
    return f"<item><title>{title}</title><link>{wrapped}</link><description>{summary}</description><pubDate>{day} Dec 2026 08:00:00 GMT</pubDate><News:Source>Paper</News:Source></item>"


@pytest.fixture
def news(monkeypatch):
    """The news sites answer with these feeds; the pages behind the links stay closed. Returns the requests."""
    asked: list[tuple[str, dict]] = []

    def install(bing: str = "", google: str = "", bing_recent: str | None = None) -> list[tuple[str, dict]]:
        async def http(_method, url, _total_s=8.0, **kwargs):
            asked.append((url, kwargs["params"]))
            feed = google if url != src.BING_NEWS_URL else bing_recent if "qft" in kwargs["params"] and bing_recent is not None else bing
            return SimpleNamespace(text=f"<rss><channel>{feed}</channel></rss>")

        monkeypatch.setattr(src, "_http", http)
        monkeypatch.setattr("bot.web.read_article", AsyncMock(return_value=""))
        return asked

    return install


async def _news(**arguments):
    result = await execute_tool("search_news", arguments, ToolContext(config={}))
    assert result.ok
    return result.content


async def test_news_have_the_articles_own_link_a_date_and_a_summary(news):
    news(_bing_item("Verstappen wins in Abu Dhabi", "Sun, 06", "He beat Piastri by 1.6 seconds.", "https://paper.example/f1?id=1&page=2"))
    content = await _news(topic="verstappen abu dhabi")
    assert "Verstappen wins in Abu Dhabi (Paper, published 06 Dec 2026) -- https://paper.example/f1?id=1&page=2" in content
    assert "by 1.6 seconds" in content


async def test_news_about_something_else_are_left_out(news):
    """Bing fills its list with whatever shares one word with the question."""
    news(_bing_item("Horse wins Dubai race", "Tue, 22") + "".join(_bing_item(f"F1 race: Verstappen wins again {n}", f"Sun, 0{n}") for n in range(1, 4)))
    content = await _news(topic="F1 race winner Verstappen")
    assert "Horse" not in content and content.count("Verstappen wins again") == 3


async def test_best_match_first_and_then_the_newest(news):
    news(_bing_item("Zelda film rumour", "Tue, 01") + _bing_item("Zelda film cast", "Wed, 23") + _bing_item("Zelda film release date", "Wed, 02"))
    content = await _news(topic="zelda film release")
    assert content.index("release date") < content.index("cast") < content.index("rumour")


async def test_older_news_fill_up_what_the_last_days_lack(news):
    older = "".join(_bing_item(f"Race result {n}", "Sun, 06") for n in range(3))
    asked = news(older, bing_recent=_bing_item("Race result today", "Thu, 24"))
    content = await _news(topic="race result", days=2)
    assert content.index("Race result today") < content.index("Race result 0")
    assert [params.get("qft") for _, params in asked] == [None, 'interval="8"']


async def test_google_news_only_help_out_when_bing_has_little(news):
    google = RSS.split("<channel>")[1].split("</channel>")[0]
    asked = news(_bing_item("Galaxy 2 on Switch 2", "Wed, 23"), google)
    content = await _news(topic="galaxy 2 switch 2")
    assert content.index("Galaxy 2 on Switch 2") < content.index("New offer brings together")
    assert [url for url, _ in asked] == [src.BING_NEWS_URL, src.GOOGLE_NEWS_RSS_URL]

    asked.clear()
    news("".join(_bing_item(f"Galaxy 2 on Switch 2, part {n}", "Wed, 23") for n in range(src.ENOUGH_NEWS)), google)
    await _news(topic="galaxy 2 switch 2")
    assert [url for url, _ in asked] == [src.BING_NEWS_URL]


async def test_news_subject_may_come_as_query(news):
    """Written like that, the question used to be answered with the day's top stories."""
    asked = news(_bing_item("Knicks win", "Wed, 23"))
    assert "Knicks win" in await _news(query="knicks")
    assert asked[0][1]["q"] == "knicks"


async def test_top_stories_come_from_google_news(news):
    asked = news(google=RSS)
    assert "news search: top stories" in await _news()
    assert len(asked) == 1 and "q" not in asked[0][1]


async def test_guardian_is_asked_when_nobody_else_has_news(news, monkeypatch):
    news()
    guardian = AsyncMock(return_value=[])
    monkeypatch.setattr("bot.news.headlines.fetch_headlines", guardian)
    assert "No news articles found" in await _news(topic="obscure")
    guardian.assert_awaited_once()


async def test_lookup_wikipedia(monkeypatch):
    article = src.WikiArticle(title="Super Mario Galaxy 2", url="https://en.wikipedia.org/wiki/SMG2", text="A 2010 game.")
    fetch = AsyncMock(return_value=article)
    monkeypatch.setattr(src, "wikipedia_article", fetch)
    result = await execute_tool("lookup_wikipedia", {"topic": "smg2", "full": True}, ToolContext(config={}))
    assert result.ok and "Super Mario Galaxy 2\nA 2010 game." in result.content
    assert fetch.await_args.kwargs["full"] is True
    monkeypatch.setattr(src, "wikipedia_article", AsyncMock(return_value=None))
    assert "No Wikipedia article" in (await execute_tool("lookup_wikipedia", {"topic": "zzz"}, ToolContext(config={}))).content
