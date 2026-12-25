"""Web content extraction and processing for the Discord bot."""

import asyncio
import json
import logging
import re
import tempfile
from html import unescape
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urljoin, urlparse

import discord
import httpx
import trafilatura
from bs4 import BeautifulSoup
from trafilatura.settings import use_config

# Import bot modules
from .rag.document_parsers import read_apart
from .url_safety import GUARD_HOOKS, UrlSafetyError
from .youtube_transcript import extract_youtube_video_id

# Configure trafilatura for better content extraction
trafilatura_config = use_config()
trafilatura_config.set("DEFAULT", "EXTRACTION_TIMEOUT", "10")  # 10 second timeout

# Pages are asked for under our own name first: Wikipedia, the Guardian and the CDC refuse a
# server that poses as Chrome. NPR, Britannica and the Mayo Clinic refuse any bot, so those
# are asked again as this browser. A newer Chrome version is refused by more sites. [REH]
BOT_USER_AGENT = "ronin-discord-bot/1.0 (self-hosted Discord bot; lookups only)"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
_REFUSED_STATUSES = frozenset({403, 406, 503})

# Held in memory, so a link to a huge file must not take the host down. [RM][IV]
MAX_PAGE_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 60_000
# Reading time grows with the square of the tags: a page of 5 MB took minutes. The longest page of
# the Python docs has 40,000, and that is more text than MAX_TEXT_CHARS. [PA][RM]
MAX_TAGS = 60_000
PDF_READ_S = 30.0  # not enough for a scan: those take minutes
_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_TEXT_TYPES = frozenset({"application/json", "application/xml", "application/yaml", "application/x-yaml"})
_HEADER_CHARSET_RE = re.compile(r"charset=[\"']?([\w-]+)", re.IGNORECASE)
_META_CHARSET_RE = re.compile(rb"<meta[^>]+charset=[\"']?([\w-]+)", re.IGNORECASE)

# What a site shows instead of the page. Always short; a long article may well contain the words. [REH]
MAX_NOTICE_CHARS = 2000
# A bot check: a heavier reader would only meet the same wall. [PAY]
BOT_WALL_MARKERS = (
    "one more step",
    "complete the security check",
    "verify you are a human",
    "just a moment",
    "checking your browser",
    "enable javascript and cookies to continue",
)
# These only stop a reader that runs no JavaScript and keeps no cookies.
_BROWSER_NOTICES = (
    "enable javascript",
    "javascript is required",
    "requires javascript",
    "cookies must be enabled",
    "before you continue to google",
)

# YouTube shows EU visitors a cookie-consent page (a menu of languages) instead of the
# real one. SOCS=CAI is its "reject all" answer; only youtube.com ever receives it. [REH]
_CONSENT_COOKIES = httpx.Cookies()
_CONSENT_COOKIES.set("SOCS", "CAI", domain=".youtube.com")

# YouTube draws its pages with JavaScript; the facts sit in meta tags and embedded JSON.
_YT_META_RE = re.compile(r'<meta (?:property|name)="(og:title|og:description|description)" content="([^"]*)"')
_YT_LISTED_TITLE_RE = re.compile(r'"lockupMetadataViewModel":\{"title":\{"content":("(?:[^"\\]|\\.)*")')
MAX_YT_LISTED_TITLES = 25
# YouTube's own filler for pages without a description; nobody on that page wrote it.
_YT_STOCK_DESCRIPTION = "Share your videos with friends, family, and the world"

# Domain-specific extraction rules
DOMAIN_RULES = {
    "youtube.com": {"type": "youtube", "extract": False},
    "youtu.be": {"type": "youtube", "extract": False},
    "twitter.com": {"type": "twitter", "extract": True, "smart_routing": True},
    "x.com": {"type": "twitter", "extract": True, "smart_routing": True},
    "fxtwitter.com": {"type": "twitter", "extract": True, "smart_routing": True},
    "reddit.com": {"type": "reddit", "extract": True},
    "github.com": {"type": "github", "extract": True},
    "wikipedia.org": {"type": "wikipedia", "extract": True},
}

# File extensions to ignore for full content extraction
IGNORE_EXTENSIONS = {
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".gz",
    ".mp3",
    ".mp4",
    ".avi",
    ".mov",
    ".wmv",
    ".flv",
    ".mkv",
    ".webm",
    ".gif",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".svg",
    ".exe",
    ".dmg",
    ".pkg",
    ".iso",
}


def get_domain_info(url: str) -> dict[str, str]:
    """Extract domain information from a URL.

    Args:
        url: The URL to analyze

    Returns:
        Dictionary with domain information

    """
    try:
        parsed = urlparse(url)
        domain = parsed.netloc.lower()

        # Remove www. prefix if present
        domain = domain.removeprefix("www.")

        # Get domain without subdomains
        domain_parts = domain.split(".")
        main_domain = ".".join(domain_parts[-2:]) if len(domain_parts) > 2 else domain

        # Check for domain-specific rules
        domain_type = "website"
        should_extract = True
        force_screenshot = False
        smart_routing = False

        for key, rule in DOMAIN_RULES.items():
            if key in domain:
                domain_type = rule["type"]
                should_extract = rule.get("extract", True)
                force_screenshot = rule.get("force_screenshot", False)
                smart_routing = rule.get("smart_routing", False)
                break

        # Check file extensions
        path = parsed.path.lower()
        if any(path.endswith(ext) for ext in IGNORE_EXTENSIONS):
            should_extract = False

        return {
            "domain": domain,
            "main_domain": main_domain,
            "type": domain_type,
            "should_extract": should_extract,
            "force_screenshot": force_screenshot,
            "smart_routing": smart_routing,
            "scheme": parsed.scheme,
            "path": parsed.path,
            "query": parsed.query,
            "fragment": parsed.fragment,
        }
    except Exception as e:
        logging.exception(f"Error parsing URL {url}: {e}")
        return {
            "domain": "unknown",
            "main_domain": "unknown",
            "type": "website",
            "should_extract": False,
        }


class Page(NamedTuple):
    """One fetched page; *url* is where any redirects ended."""

    body: bytes
    content_type: str
    url: str


async def _get_page(client: httpx.AsyncClient, url: str, user_agent: str, timeout: httpx.Timeout) -> Page:
    async with client.stream("GET", url, headers={"User-Agent": user_agent}, timeout=timeout) as response:
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > MAX_PAGE_BYTES:
                msg = f"page is larger than {MAX_PAGE_BYTES} bytes"
                raise ValueError(msg)
        return Page(bytes(body), response.headers.get("Content-Type", "application/octet-stream"), str(response.url))


async def get_page(client: httpx.AsyncClient, url: str, timeout: float, browser: str = USER_AGENT) -> Page:
    """Ask as ourselves, then as *browser* if that was refused or ignored. [REH][PA]

    *timeout* is how long to wait to connect, and for an answer over both tries.

    Raises httpx errors, and ValueError for a page over MAX_PAGE_BYTES.
    """
    try:
        return await _get_page(client, url, BOT_USER_AGENT, httpx.Timeout(timeout, read=timeout / 3))
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in _REFUSED_STATUSES:
            raise
    except httpx.ReadTimeout:
        logging.debug("web.fetch no answer for %s under our own name", url[:200])
    return await _get_page(client, url, browser, httpx.Timeout(timeout, read=timeout * 2 / 3))


async def fetch_url_content(url: str, timeout: float = 15) -> tuple[bytes, str] | None:
    """Fetch a URL as (body, content type), or None. Never raises.

    Every address is checked before it is contacted, redirect targets included. [SFT]
    """
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "DNT": "1",
        "Upgrade-Insecure-Requests": "1",
    }

    try:
        async with httpx.AsyncClient(headers=headers, cookies=_CONSENT_COOKIES, follow_redirects=True, event_hooks=GUARD_HOOKS) as client:
            page = await get_page(client, url, timeout)
            if (urlparse(page.url).hostname or "").startswith("consent."):
                logging.info(f"{url} only shows a cookie question.")
                return None
            logging.info(f"Successfully fetched {url} with httpx.")
            return page.body, page.content_type
    except UrlSafetyError as exc:
        logging.warning("URL safety blocked: %s", exc)
        return None
    except httpx.HTTPStatusError as e:
        logging.info(f"HTTP {e.response.status_code} for {url}: {str(e)[:160]}")
        return None
    except httpx.RequestError as e:
        logging.info(f"Network error for {url}: {type(e).__name__} {str(e)[:160]}")
        return None
    except Exception as e:  # noqa: BLE001 - defense-in-depth net after precise handlers; logged, None fallback
        logging.info(f"fetch_url_content gave up on {url}: {str(e)[:200]}")
        return None


def extract_metadata(html: str, url: str) -> dict[str, str]:
    """Extract metadata from HTML content.

    Args:
        html: The HTML content
        url: The URL the HTML was fetched from

    Returns:
        Dictionary with extracted metadata

    """
    metadata = {
        "title": "",
        "description": "",
        "image": "",
        "site_name": "",
        "url": url,
        "type": "website",
    }

    try:
        soup = BeautifulSoup(html, "html.parser")

        # Try to get OpenGraph metadata first
        og_props = {}
        for meta in soup.find_all("meta", property=lambda x: x and x.startswith("og:")):
            prop = meta["property"][3:]  # Remove 'og:' prefix
            og_props[prop] = meta.get("content", "")

        # Use OpenGraph data if available
        if og_props:
            metadata.update(
                {
                    "title": og_props.get("title", ""),
                    "description": og_props.get("description", ""),
                    "image": og_props.get("image", ""),
                    "site_name": og_props.get("site_name", ""),
                    "type": og_props.get("type", "website"),
                },
            )

        # Fall back to standard metadata
        if not metadata["title"]:
            title_tag = soup.find("title")
            if title_tag:
                metadata["title"] = title_tag.get_text(strip=True)

        if not metadata["description"]:
            meta_desc = soup.find("meta", attrs={"name": "description"})
            if meta_desc and meta_desc.get("content"):
                metadata["description"] = meta_desc["content"]

        # Get favicon
        favicon = soup.find("link", rel=lambda x: x and "icon" in x.lower())
        if favicon and favicon.get("href"):
            metadata["favicon"] = urljoin(url, favicon["href"])

        # Clean up text
        for key in ["title", "description", "site_name"]:
            if key in metadata:
                text = metadata[key]
                # Remove extra whitespace and newlines
                text = " ".join(text.split())
                metadata[key] = text

        return metadata

    except Exception as e:
        logging.exception(f"Error extracting metadata from {url}: {e}")
        return metadata


def extract_main_content(html: str, url: str) -> dict[str, str]:
    """Extract the main content from HTML using trafilatura.

    Args:
        html: The HTML content
        url: The URL the HTML was fetched from

    Returns:
        Dictionary with extracted content and metadata

    """
    try:
        # Use trafilatura to extract main content
        result = trafilatura.extract(
            html,
            include_links=True,
            include_tables=True,
            include_images=True,
            output_format="json",
            url=url,
            config=trafilatura_config,
        )

        if not result:
            return {"content": "", "text": ""}

        # Parse the JSON result
        data = json.loads(result)

        # Extract relevant fields
        return {
            "title": data.get("title", ""),
            "author": data.get("author", ""),
            "date": data.get("date", ""),
            "categories": data.get("categories", []),
            "tags": data.get("tags", []),
            "content": data.get("text", ""),
            "text": data.get("text", ""),
            "url": url,
            "language": data.get("language", ""),
            "excerpt": data.get("excerpt", ""),
            "sitename": data.get("sitename", ""),
            "image": data.get("image", ""),
            "word_count": len(data.get("text", "").split()),
        }

    except Exception as e:
        logging.exception(f"Error extracting text from HTML: {e}")
        return {"content": "", "text": ""}


def _youtube_page_text(page: str, url: str) -> str:
    """Return a YouTube page's title, description and listed video titles, or "".

    Generic extraction only ever found the footer links here. [REH]
    """
    meta = {name: unescape(value).strip() for name, value in _YT_META_RE.findall(page)}
    if not meta.get("og:title"):
        return ""
    description = meta.get("og:description") or meta.get("description")
    lines = [meta["og:title"], description if description != _YT_STOCK_DESCRIPTION else None]
    # A video's own page lists recommendations, which say nothing about that video.
    if not extract_youtube_video_id(url):
        titles = [json.loads(raw) for raw in dict.fromkeys(_YT_LISTED_TITLE_RE.findall(page))]
        if titles:
            lines += ["Listed on this page:", *(f"- {title}" for title in titles[:MAX_YT_LISTED_TITLES])]
    return "\n".join(dict.fromkeys(line for line in lines if line))


def should_extract_text(content_type: str) -> dict[str, bool]:
    """Determine if text extraction should be performed based on the content type.

    Args:
        content_type: The content type

    Returns:
        A dictionary with a single key 'should_extract' indicating whether text extraction should be performed

    """
    if content_type.startswith("text/html"):
        return {"should_extract": True}
    return {"should_extract": False}


def _notice_in(text: str | None, notices: tuple[str, ...]) -> str | None:
    if not text or len(text) > MAX_NOTICE_CHARS:
        return None
    lowered = text.lower()
    return next((notice for notice in notices if notice in lowered), None)


def is_bot_wall(text: str | None) -> str | None:
    """The bot-check phrase in *text* if a bot check is all the page shows, else None. [PAY]"""
    return _notice_in(text, BOT_WALL_MARKERS)


def cut_page(page: str) -> str:
    """*page* up to its MAX_TAGS-th tag."""
    parts = page.split("<", MAX_TAGS)
    return page[: -len(parts[-1]) - 1] if len(parts) > MAX_TAGS else page


def decode_page(body: bytes, content_type: str) -> str:
    """*body* as text, in the charset its header or its meta tag names, else UTF-8. [REH]"""
    if header := _HEADER_CHARSET_RE.search(content_type):
        charset = header[1]
    else:
        meta = _META_CHARSET_RE.search(body[:4096])
        charset = meta[1].decode("ascii", errors="ignore") if meta else "utf-8"
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _read_page(body: bytes, content_type: str, url: str) -> dict[str, Any]:
    """The page's text as process_url fields. Can take seconds: never call it on the event loop. [PA]"""
    kind = content_type.lower().partition(";")[0].strip()
    if kind in _HTML_TYPES:
        page = cut_page(decode_page(body, content_type))
        if get_domain_info(url).get("type") == "youtube" and (text := _youtube_page_text(page, url)):
            # "complete": short because the page is, not because a paywall cut it.
            return {"text": text, "complete": True}
        text = trafilatura.extract(page, url=url, config=trafilatura_config) or ""
        if not text or _notice_in(text, BOT_WALL_MARKERS + _BROWSER_NOTICES):
            return {"error": "empty_or_js_only"}
        return {"text": text[:MAX_TEXT_CHARS]}
    if kind.startswith("text/") or kind in _TEXT_TYPES:
        text = decode_page(body, content_type).strip()[:MAX_TEXT_CHARS]
        return {"text": text, "complete": True} if text else {"error": "empty_file"}
    return {"error": "unsupported_content_type"}


async def read_article(url: str, timeout: float) -> str:
    """The main text of a web page; "" when it has none, or none in *timeout* seconds. Never raises. [REH]"""
    fetched = await fetch_url_content(url, timeout)
    return (await asyncio.to_thread(_read_page, *fetched, url)).get("text") or "" if fetched else ""


async def _read_pdf(body: bytes) -> dict[str, Any]:
    """The text of a PDF as process_url fields."""
    with tempfile.NamedTemporaryFile(suffix=".pdf") as file:
        await asyncio.to_thread(Path(file.name).write_bytes, body)
        try:
            text, _ = await read_apart(Path(file.name), ".pdf", PDF_READ_S)
        except ValueError as exc:
            logging.info("web.pdf_unreadable error=%s", exc)
            return {"error": "pdf_without_text"}
    return {"text": text[:MAX_TEXT_CHARS], "complete": True}


async def process_url(url: str) -> dict[str, Any]:
    """Process a URL, using smart routing for Twitter/X.com URLs and falling back to text extraction."""
    domain_info = get_domain_info(url)
    # Screenshot fallback removed; screenshots are command-gated via !ss
    smart_routing = domain_info.get("smart_routing", False)

    # 1. Smart routing for Twitter/X.com URLs (detect media first)
    if smart_routing:
        logging.info(f"🧠 Smart routing enabled for {url}. Checking for media content...")

        try:
            # Import media capability detector
            from .media_capability import is_twitter_video_url

            # Check if this Twitter URL contains video/audio
            probe_result = await is_twitter_video_url(url)

            if probe_result.is_media_capable:
                logging.info(f"🎥 Media detected in Twitter URL {url}. Routing to yt-dlp flow.")
                # Return special indicator that this should be routed to yt-dlp
                return {
                    "url": url,
                    "text": None,
                    "screenshot_path": None,
                    "error": None,
                    "route_to_ytdlp": True,
                }
            logging.info(f"📝 No media in Twitter URL {url}. Proceeding with text extraction (no auto-screenshot).")

        except Exception as e:  # noqa: BLE001 - smart-routing fallback: failure continues to text extraction (logged below)
            logging.exception(f"❌ Smart routing failed for {url}: {e}. Continuing with text extraction.")

    # 2. Fetch and read the page; the caller decides what to try when there is no text.
    result: dict[str, Any] = {"url": url, "text": None, "screenshot_path": None, "error": None}
    try:
        fetched = await fetch_url_content(url)
        if fetched is None:
            return result | {"error": "fetch_failed"}
        body, content_type = fetched
        if body.startswith(b"%PDF-") or content_type.lower().startswith("application/pdf"):
            return result | await _read_pdf(body)
        return result | await asyncio.to_thread(_read_page, body, content_type, url)
    except Exception as e:
        logging.exception(f"Reading {url} failed: {e}")
        return result | {"error": f"All content extraction methods failed for {url}."}


async def get_url_preview(url: str) -> discord.Embed:
    """Create a Discord embed preview for a URL.

    Args:
        url: The URL to create a preview for

    Returns:
        A Discord Embed object

    """
    try:
        domain_info = get_domain_info(url)
        title = domain_info.get("domain", "Link Preview")

        embed = discord.Embed(
            title=title,
            url=url,
            description=f"[Click to open]({url})",
            color=discord.Color.blue(),
        )

        embed.set_footer(text=domain_info.get("domain", ""))

        return embed

    except Exception as e:
        logging.error(f"Error creating URL preview for {url}: {e}", exc_info=True)

        # Fallback to a simple embed
        return discord.Embed(
            title="Link Preview",
            url=url,
            description=f"[Click to open]({url})\n\n*Preview unavailable*",
            color=discord.Color.blue(),
        )
