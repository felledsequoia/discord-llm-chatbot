"""Fetching and reading one page: who we say we are, what we can read, and staying responsive. [REH][PA]"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from unittest.mock import AsyncMock, patch

import httpx
import pymupdf
import pytest
from bs4 import BeautifulSoup

from bot import web
from bot.web_extraction_service import WebExtractionService, _outer_paragraphs

URL = "https://example.com/page"
ARTICLE = "<html><body><article><h1>Cats</h1>" + "<p>Cats sleep for most of the day and hunt at dusk.</p>" * 12 + "</article></body></html>"


@pytest.fixture
def site(monkeypatch):
    """Answers every request with the given handler; records the names we used."""
    names: list[str] = []
    real_client = httpx.AsyncClient

    def serve(handler: Callable[[httpx.Request], httpx.Response]) -> list[str]:
        def answer(request: httpx.Request) -> httpx.Response:
            names.append(request.headers["user-agent"])
            return handler(request)

        monkeypatch.setattr(web.httpx, "AsyncClient", lambda **kw: real_client(**kw, transport=httpx.MockTransport(answer)))
        return names

    with patch("bot.url_safety.validate_url_with_dns", new=AsyncMock()):
        yield serve


def _file(body: bytes, content_type: str) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _request: httpx.Response(200, headers={"content-type": content_type}, content=body)


def _html(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, html=ARTICLE)


# ---------------------------------------------------------------- who we say we are


async def test_page_is_asked_for_under_our_own_name(site) -> None:
    names = site(_html)
    assert "hunt at dusk" in (await web.process_url(URL))["text"]
    assert names == [web.BOT_USER_AGENT]


@pytest.mark.parametrize("status", [403, 406, 503])
async def test_a_site_that_refuses_bots_is_asked_again_as_a_browser(site, status: int) -> None:
    names = site(lambda r: httpx.Response(status) if r.headers["user-agent"] == web.BOT_USER_AGENT else _html(r))
    assert "hunt at dusk" in (await web.process_url(URL))["text"]
    assert names == [web.BOT_USER_AGENT, web.USER_AGENT]


async def test_a_site_that_ignores_bots_is_asked_again_as_a_browser(site) -> None:
    def ignore_bots(request: httpx.Request) -> httpx.Response:
        if request.headers["user-agent"] == web.BOT_USER_AGENT:
            raise httpx.ReadTimeout("no answer", request=request)
        return _html(request)

    names = site(ignore_bots)
    assert "hunt at dusk" in (await web.process_url(URL))["text"]
    assert len(names) == 2


async def test_a_missing_page_is_asked_for_once(site) -> None:
    names = site(lambda _r: httpx.Response(404))
    assert (await web.process_url(URL))["error"] == "fetch_failed"
    assert len(names) == 1


# ---------------------------------------------------------------- what we can read


@pytest.mark.parametrize("content_type", ["application/pdf", "application/octet-stream"])
async def test_pdf_is_read(site, content_type: str) -> None:
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "Quarterly cat census")
        site(_file(doc.tobytes(), content_type))
    page = await web.process_url(URL)
    assert page["text"] == "Quarterly cat census"
    assert page["complete"], "a short file is not a paywalled article"


async def test_damaged_pdf_is_reported(site) -> None:
    site(_file(b"%PDF-1.7 cut off", "application/pdf"))
    assert (await web.process_url(URL))["error"] == "pdf_without_text"


@pytest.mark.parametrize(("body", "content_type"), [(b"meow\n", "text/plain"), (b'{"cat": true}', "application/json; charset=utf-8")])
async def test_plain_text_and_data_files_are_read(site, body: bytes, content_type: str) -> None:
    site(_file(body, content_type))
    assert (await web.process_url(URL))["text"] == body.decode().strip()


@pytest.mark.parametrize(
    ("content_type", "head"),
    [("text/html", '<meta http-equiv="Content-Type" content="text/html;charset=Shift_JIS">'), ("text/html; charset=Shift_JIS", "")],
)
async def test_page_is_read_in_its_own_encoding(site, content_type: str, head: str) -> None:
    page = f"<html><head>{head}</head><body><article>{'<p>吾輩は猫である。名前はまだ無い。</p>' * 12}</article></body></html>"
    site(_file(page.encode("shift_jis"), content_type))
    assert "吾輩は猫である" in (await web.process_url(URL))["text"]


async def test_unknown_encoding_falls_back_to_utf8() -> None:
    assert web.decode_page("né".encode(), "text/html; charset=nonsense") == "né"


@pytest.mark.parametrize(
    "notice",
    [
        "Checking your browser before accessing pmc.ncbi.nlm.nih.gov ... Click here if you are not automatically redirected after 5 seconds.",
        "In order to continue, we need to verify that you're not a robot. Enable JavaScript and then reload the page.",
        "Cookies must be enabled. Enable cookies for pubmed.ncbi.nlm.nih.gov and reload this page to continue.",
    ],
)
async def test_a_notice_is_not_passed_off_as_the_page(site, notice: str) -> None:
    site(lambda _r: httpx.Response(200, html=f"<html><body><article><p>{notice}</p></article></body></html>"))
    page = await web.process_url(URL)
    assert page["text"] is None
    assert page["error"] == "empty_or_js_only"


@pytest.mark.parametrize("words", ["Just a moment later it was gone.", "Please enable JavaScript to see the comments.", "Subscribe to our newsletter about cookies."])
async def test_an_article_keeps_every_line(site, words: str) -> None:
    site(
        lambda _r: httpx.Response(
            200, html=ARTICLE.replace("<h1>Cats</h1>", f"<h1>Cats</h1><p>{words}</p>").replace("</article>", "<p>Whiskers help a cat judge whether a gap is wide enough to pass.</p>" * 30 + "</article>")
        )
    )
    assert words in (await web.process_url(URL))["text"]


async def test_an_article_is_read_for_a_search(site) -> None:
    site(_html)
    assert "hunt at dusk" in await web.read_article(URL, 5)


@pytest.mark.parametrize("answer", [lambda _r: httpx.Response(404), _file(b"\x89PNG", "image/png"), _file(b"", "text/html")])
async def test_no_article_is_no_error(site, answer) -> None:
    site(answer)
    assert await web.read_article(URL, 5) == ""


async def test_a_cookie_question_is_not_the_page(site) -> None:
    """Google sends every European visitor there first, and its text says nothing about the subject."""

    def ask_first(request: httpx.Request) -> httpx.Response:
        if request.url.host == "example.com":
            return httpx.Response(302, headers={"location": "https://consent.example.com/m?continue=x"})
        return _html(request)

    site(ask_first)
    assert await web.read_article(URL, 5) == ""


async def test_image_is_not_text(site) -> None:
    site(_file(b"\x89PNG", "image/png"))
    assert (await web.process_url(URL))["error"] == "unsupported_content_type"


async def test_huge_page_is_dropped(site, monkeypatch) -> None:
    monkeypatch.setattr(web, "MAX_PAGE_BYTES", 1000)
    site(_file(b"x" * 1001, "text/plain"))
    assert (await web.process_url(URL))["error"] == "fetch_failed"


async def test_a_page_of_endless_tags_is_read_up_to_a_point(site, monkeypatch) -> None:
    """Reading time grows with the square of the tags: 5 MB of them kept a thread busy for minutes."""
    monkeypatch.setattr(web, "MAX_TAGS", 25)
    site(lambda _r: httpx.Response(200, html=ARTICLE.replace("</article>", "<p>The last line.</p></article>")))
    text = (await web.process_url(URL))["text"]
    assert "hunt at dusk" in text
    assert "last line" not in text


def test_a_short_page_is_not_cut() -> None:
    assert web.cut_page(ARTICLE) == ARTICLE


def test_a_paragraph_nobody_closed_is_read_once() -> None:
    """It holds all that follow it, and the text of each of those was read again: minutes for a long page."""
    page = "<html><body>" + "".join(f"<div><p>Line {n} of the harbour log.</p></div>" for n in range(3)) + "".join(f"<p>Entry {n} of the ferry log." for n in range(30))
    texts = _outer_paragraphs(BeautifulSoup(page, "html.parser"))
    assert texts[:3] == [f"Line {n} of the harbour log." for n in range(3)]
    assert len(texts) == 4
    assert WebExtractionService._parse_html_for_text(page, URL)["text"] == texts[3] == " ".join(f"Entry {n} of the ferry log." for n in range(30))


# ---------------------------------------------------------------- staying responsive


async def test_bot_keeps_running_while_a_big_page_is_read(site, monkeypatch) -> None:
    def slow_extract(*_args, **_kwargs) -> str:
        time.sleep(0.3)
        return "text of a very big page"

    monkeypatch.setattr(web.trafilatura, "extract", slow_extract)
    site(_html)
    reading = asyncio.create_task(web.process_url(URL))
    longest = 0.0
    while not reading.done():
        before = time.perf_counter()
        await asyncio.sleep(0.005)
        longest = max(longest, time.perf_counter() - before)

    assert (await reading)["text"] == "text of a very big page"
    assert longest < 0.2
