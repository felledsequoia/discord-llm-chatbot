"""Every fetcher that takes a link from chat, or from a page, stays off internal addresses. [SFT]"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from bot import openai_backend, url_classifier, web
from bot.exceptions import APIError, UrlSafetyError
from bot.news.providers import rss
from bot.utils.file_utils import download_file, download_robust_image
from bot.web_extraction_service import WebExtractionService

URL = "https://example.com/page"


async def _tier_a(url: str) -> None:
    with pytest.raises(UrlSafetyError):
        await WebExtractionService()._tier_a_httpx(url)


@pytest.mark.parametrize(
    ("fetch", "refused"),
    [
        (web.fetch_url_content, None),
        (rss._safe_get, None),
        (_tier_a, None),
        (url_classifier.detect_url_content_type, (None, None)),
        (url_classifier.download_url_to_temp, (None, "SSRF blocked: URL targets forbidden IP address: 192.168.1.1")),
    ],
)
async def test_redirect_inside_is_not_followed(monkeypatch, fetch: Callable[[str], Awaitable[Any]], refused: Any) -> None:
    contacted: list[str] = []

    def redirect(request: httpx.Request) -> httpx.Response:
        contacted.append(request.url.host)
        return httpx.Response(302, headers={"location": "http://192.168.1.1/admin"})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(**kw, transport=httpx.MockTransport(redirect)))
    with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("8.8.8.8", 0))]):
        assert await fetch(URL) == refused

    assert contacted == ["example.com"]


@pytest.fixture
async def internal_service() -> AsyncIterator[tuple[str, list[int]]]:
    """A name that passes the checks on its text but leads to this machine, and who called there."""
    calls: list[int] = []

    async def accept(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        calls.append(1)
        writer.close()

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    async with server:
        yield f"http://internal.test:{server.sockets[0].getsockname()[1]}/cat.png", calls


@pytest.fixture
def name_leads_inside(monkeypatch) -> None:
    async def resolve(_self: Any, host: str, port: int = 0, family: int = 0) -> list[dict[str, Any]]:
        return [{"hostname": host, "host": "127.0.0.1", "port": port, "family": 2, "proto": 6, "flags": 0}]

    monkeypatch.setattr("aiohttp.resolver.ThreadedResolver.resolve", resolve)
    monkeypatch.setattr("aiohttp.resolver.AsyncResolver.resolve", resolve)


@pytest.mark.usefixtures("name_leads_inside")
async def test_file_download_does_not_connect_inside(internal_service: tuple[str, list[int]], tmp_path: Path) -> None:
    url, calls = internal_service
    assert await download_file(url, tmp_path / "cat.png") is False
    assert calls == []


@pytest.mark.usefixtures("name_leads_inside")
async def test_embed_image_download_does_not_connect_inside(internal_service: tuple[str, list[int]], tmp_path: Path) -> None:
    url, calls = internal_service
    assert await download_robust_image(SimpleNamespace(url=url, fallback_urls=[]), str(tmp_path / "cat.png")) is False
    assert calls == []


@pytest.mark.usefixtures("name_leads_inside")
async def test_image_for_the_vision_model_does_not_connect_inside(internal_service: tuple[str, list[int]]) -> None:
    url, calls = internal_service
    try:
        with pytest.raises(APIError, match="refused to connect to internal address"):
            await openai_backend.get_base64_image(url)
    finally:
        await openai_backend._get_image_session().close()
    assert calls == []
