"""The browser that takes over when the screenshot service fails. [REH][SFT]"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import Error as PlaywrightError

from bot.utils import external_api, playwright_helpers

URL = "http://8.8.8.8/cats"


@pytest.fixture
def page(monkeypatch, tmp_path: Path) -> SimpleNamespace:
    """The page of a browser server that only offers what Playwright really offers."""
    page = SimpleNamespace(url=URL, route=AsyncMock(), goto=AsyncMock(), screenshot=AsyncMock())
    browser = SimpleNamespace(new_context=AsyncMock(return_value=SimpleNamespace(new_page=AsyncMock(return_value=page), close=AsyncMock())), close=AsyncMock())

    @asynccontextmanager
    async def playwright():
        yield SimpleNamespace(chromium=SimpleNamespace(connect=AsyncMock(return_value=browser)))

    monkeypatch.setattr("playwright.async_api.async_playwright", playwright)
    monkeypatch.setenv("PW_SERVER_URL", "ws://localhost:9999")
    monkeypatch.setattr(external_api, "SCREENSHOT_CACHE_DIR", tmp_path)
    return page


async def test_browser_takes_the_screenshot(page: SimpleNamespace, tmp_path: Path) -> None:
    path = str(tmp_path / "8_8_8_8_cats.png")
    assert await external_api._playwright_screenshot(URL) == path
    page.screenshot.assert_awaited_once_with(path=path)


async def test_page_that_redirects_inside_is_not_photographed(page: SimpleNamespace) -> None:
    page.url = "http://192.168.1.1/admin"
    assert await external_api._playwright_screenshot(URL) is None
    page.screenshot.assert_not_awaited()


@pytest.mark.parametrize(("url", "allowed"), [("http://8.8.8.8/cat.png", True), ("http://192.168.1.1/admin", False), ("http://localhost:5000/", False)])
async def test_page_cannot_load_anything_from_inside(url: str, allowed: bool) -> None:
    page = SimpleNamespace(route=AsyncMock())
    await playwright_helpers.block_internal_requests(page)
    _, check = page.route.await_args.args

    route = SimpleNamespace(request=SimpleNamespace(url=url), abort=AsyncMock(), continue_=AsyncMock())
    await check(route)

    assert route.continue_.await_count == allowed
    assert route.abort.await_count == (not allowed)


async def test_health_follows_real_connections(monkeypatch) -> None:
    monkeypatch.setenv("PW_SERVER_URL", "ws://localhost:9999")
    monkeypatch.setattr(playwright_helpers, "_pw_health_available", None)
    monkeypatch.setattr(playwright_helpers, "_pw_consecutive_failures", 0)
    chromium = SimpleNamespace(connect=AsyncMock(side_effect=PlaywrightError("refused")))

    for _ in range(2):
        await playwright_helpers.connect_browser(chromium)
    assert playwright_helpers.get_playwright_health() == {"available": False, "consecutive_failures": 2, "degraded": True}

    chromium.connect = AsyncMock()
    await playwright_helpers.connect_browser(chromium)
    assert playwright_helpers.get_playwright_health() == {"available": True, "consecutive_failures": 0, "degraded": False}
