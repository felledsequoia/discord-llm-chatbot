"""Shared Playwright connection helper.

All places that do browser automation MUST use this to connect to the
remote Playwright server.  When PW_SERVER_URL is not set, browser-driven
extraction is unavailable -- there is no local-browser fallback.
"""

from __future__ import annotations

import contextlib
import os
import time

from playwright.async_api import Browser, BrowserType, Page, Route
from playwright.async_api import Error as PlaywrightError

from bot.url_safety import UrlSafetyError, validate_url_with_dns

from .logging import get_logger

logger = get_logger(__name__)

# Local warning suppressor for Playwright-specific rate limiting [Phase 18]
_pw_warn_last: float = 0.0
_PW_WARN_COOLDOWN: float = 60.0


def _rate_limit_warn(msg: str, *args) -> None:
    """Log warning at most once per _PW_WARN_COOLDOWN seconds."""
    global _pw_warn_last
    now = time.monotonic()
    if now - _pw_warn_last < _PW_WARN_COOLDOWN:
        return
    _pw_warn_last = now
    logger.warning(msg, *args)


# ---- Health, as seen by the last real connection ---------------------------

_pw_health_available: bool | None = None
_pw_consecutive_failures: int = 0


def _record_health(available: bool) -> None:
    global _pw_health_available, _pw_consecutive_failures
    _pw_health_available = available
    _pw_consecutive_failures = 0 if available else _pw_consecutive_failures + 1


def get_playwright_health() -> dict:
    """Return the current Playwright health snapshot (non-blocking).

    Returns a dict with keys: available (bool, or None before the first connection),
    consecutive_failures (int), degraded (bool).
    """
    return {
        "available": _pw_health_available,
        "consecutive_failures": _pw_consecutive_failures,
        "degraded": _pw_consecutive_failures >= 2,
    }


def _pw_server_url() -> str | None:
    """Return the WebSocket endpoint for the remote Playwright server,
    or None if no server is configured.

    Accepts http:// or ws:// URLs and normalises to ws://.
    """
    raw = os.getenv("PW_SERVER_URL", "").strip()
    if not raw:
        return None
    # Normalise http(s):// to ws:// -- Playwright servers speak WS, not CDP.
    if raw.startswith("http://"):
        raw = "ws://" + raw[len("http://") :]
    elif raw.startswith("https://"):
        raw = "wss://" + raw[len("https://") :]
    elif not raw.startswith("ws"):
        # Assume bare host:port, prefix with ws://
        raw = "ws://" + raw
    return raw


async def connect_browser(browser_type: BrowserType) -> Browser | None:
    """Connect to the remote Playwright server if configured.

    Returns a Browser on success, None if PW_SERVER_URL is not set or
    the server is unreachable.
    """
    ws_url = _pw_server_url()
    if ws_url is None:
        return None

    logger.info(f"Connecting to remote Playwright server at {ws_url}")
    try:
        browser = await browser_type.connect(ws_url, timeout=30_000)
        _record_health(True)
        logger.info("Connected to remote Playwright server")
        return browser
    except PlaywrightError as exc:
        _record_health(False)
        # Rate-limit repeated Playwright connection warnings [Phase 18]
        _rate_limit_warn("Playwright remote server unreachable at %s: %s", ws_url, exc)
        return None


async def block_internal_requests(page: Page) -> None:
    """Abort whatever *page* asks of an internal address, such as an iframe of our router. [SFT]

    Playwright shows no redirect hops here, so check ``page.url`` too after a navigation.
    """

    async def check(route: Route) -> None:
        with contextlib.suppress(PlaywrightError):  # the page closed meanwhile
            try:
                await validate_url_with_dns(route.request.url)
            except UrlSafetyError:
                await route.abort()
            else:
                await route.continue_()

    await page.route("**/*", check)


# Phase 16: Resource blocking patterns for text-only extraction.
# Blocks heavy/unnecessary resources to reduce bandwidth and memory.
_PW_BLOCKED_RESOURCE_TYPES = frozenset(
    [
        "image",
        "font",
        "media",  # audio/video
        "stylesheets",  # CSS (not needed for text extraction)
        "websocket",
        "manifest",
        "other",
    ],
)


async def create_text_only_context(
    browser: Browser,
    block_resources: bool = True,
    extra_route_handler=None,
) -> object:
    """Create a browser context optimized for text-only extraction.

    Blocks images, fonts, media, stylesheets, and other heavy resources
    to save bandwidth and memory.  Returns a BrowserContext.

    If block_resources=False, creates a normal context without blocking.
    """
    if not block_resources:
        return await browser.new_context()

    ctx = await browser.new_context()

    async def _block_route(route) -> None:
        if route.request.resource_type in _PW_BLOCKED_RESOURCE_TYPES:
            await route.abort()
        else:
            await route.continue_()

    await ctx.route("**/*", _block_route)
    return ctx
