"""Fetching and reading one page: who we say we are, what we can read, and staying responsive. [REH][PA]"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from unittest.mock import AsyncMock, patch

import fitz
import httpx
import pytest

from bot import web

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
    with fitz.open() as doc:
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


async def test_image_is_not_text(site) -> None:
    site(_file(b"\x89PNG", "image/png"))
    assert (await web.process_url(URL))["error"] == "unsupported_content_type"


async def test_huge_page_is_dropped(site, monkeypatch) -> None:
    monkeypatch.setattr(web, "MAX_PAGE_BYTES", 1000)
    site(_file(b"x" * 1001, "text/plain"))
    assert (await web.process_url(URL))["error"] == "fetch_failed"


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
