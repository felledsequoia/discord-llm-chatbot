"""YouTube captions: the words of a video without downloading or transcribing its sound.

yt-dlp lists the caption tracks of a video, and the best one is fetched. On any failure the
answer is None, and the caller goes on to transcribe the sound.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from . import ytdlp_probe_cache
from .http_client import RequestConfig, get_http_client
from .utils.env import get_bool, get_float, get_int
from .utils.logging import get_logger
from .utils.process import run_program

logger = get_logger(__name__)

_YT_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}

_YT_ID_RE = re.compile(r"^[0-9A-Za-z_-]{6,}$")
_CACHE_DIR = Path("cache/youtube_transcripts")
# When YouTube refuses one track it refuses the next ones too, and every further try only
# delays the transcription of the sound. [REH][PA]
_MAX_TRACKS = 3


@dataclass
class YouTubeTranscriptResult:
    video_id: str
    url: str
    text: str
    title: str
    uploader: str
    duration_s: float
    source: str
    language: str
    cached_at: float
    cache_hit: bool = False


def _youtube_path(url: str) -> tuple[str, str, str]:
    """(host, path, query) of a YouTube link; three empty strings for any other. [IV]"""
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
    except (ValueError, AttributeError):  # e.g. "https://[broken"
        return "", "", ""
    return (host, parsed.path, parsed.query) if host in _YT_HOSTS else ("", "", "")


def is_youtube_shorts(url: str) -> bool:
    """Check if a YouTube URL is a Shorts video."""
    return _youtube_path(url)[1].startswith("/shorts/")


def extract_youtube_video_id(url: str) -> str | None:
    host, path, query = _youtube_path(url)
    first, _, rest = path.lstrip("/").partition("/")
    if host.endswith("youtu.be"):
        video_id = first
    elif first == "watch":
        video_id = (parse_qs(query).get("v") or [""])[0].strip()
    elif first in {"shorts", "embed", "live", "v"}:
        video_id = rest.split("/", 1)[0]
    else:
        return None
    return video_id if _YT_ID_RE.fullmatch(video_id) else None


def _find_ytdlp_bin() -> str | None:
    candidates = [os.getenv(key, "").strip() for key in ("YOUTUBE_TRANSCRIPT_YTDLP_BIN", "YTDLP_BIN", "YT_DLP_BIN")]
    return next((found for name in (*candidates, "yt-dlp", "./.venv/bin/yt-dlp") if name and (found := shutil.which(name))), None)


async def _run_ytdlp_probe(video_id: str, timeout_s: float) -> dict[str, Any] | None:
    """What yt-dlp knows about a video, or None."""
    browser = os.getenv("VIDEO_COOKIES_FROM_BROWSER", "").strip()
    cookie_file = os.getenv("VIDEO_COOKIES_FILE", "").strip()

    # Share the payload with the audio-ingest probe downstream: without this the
    # same video is dumped twice per STT job, seconds apart. [PA]
    identity = ytdlp_probe_cache.key_for_youtube_id(video_id)
    signature = ytdlp_probe_cache.cookie_signature(browser=browser, cookie_file=cookie_file)
    cached = ytdlp_probe_cache.get(identity, signature)
    if cached is not None:
        logger.info("yt.transcript.ytdlp_probe.reuse identity=%s", identity[:60])
        return cached

    ytdlp_bin = _find_ytdlp_bin()
    if not ytdlp_bin:
        return None
    cmd = [ytdlp_bin, "--dump-single-json", "--skip-download", "--no-playlist", "--quiet", "--no-warnings"]
    cmd += [*ytdlp_probe_cache.QUICK_YOUTUBE, "--ignore-no-formats-error"]
    if browser:
        cmd += ["--cookies-from-browser", browser]
    elif cookie_file:
        cmd += ["--cookies", cookie_file]
    cmd += ["--", f"https://www.youtube.com/watch?v={video_id}"]

    try:
        code, output, errors = await run_program(*cmd, timeout_s=timeout_s)
        payload = json.loads(output) if code == 0 else None
    except (OSError, ValueError) as exc:  # TimeoutError is an OSError
        logger.info("yt.transcript.ytdlp_probe_failed err=%s %s", type(exc).__name__, exc)
        return None
    if not isinstance(payload, dict):
        logger.info("yt.transcript.ytdlp_probe_failed code=%s err=%s", code, errors.decode("utf-8", "ignore")[:220])
        return None
    ytdlp_probe_cache.put(identity, signature, payload)
    return payload


def _caption_tracks(info: dict[str, Any]) -> list[tuple[str, str, str]]:
    """(source, language, link) of the tracks in the video's own words, best first.

    Nearly all of the 157 languages that yt-dlp lists are machine translations made on
    request (``tlang``). YouTube refuses most of them with HTTP 429, and trying the list
    from the top then gave Abkhazian. [REH]
    """
    sources = ["subtitles"]  # written by people
    if get_bool("YOUTUBE_TRANSCRIPT_ALLOW_ASR", True):
        sources.append("automatic_captions")
    tracks: dict[tuple[str, str], str] = {}
    for source in sources:
        for name, links in (info.get(source) or {}).items():
            for link in links or ():
                url = str(link.get("url") or "")
                if link.get("ext") == "json3" and "tlang" not in parse_qs(urlparse(url).query):
                    tracks.setdefault((source, name.removesuffix("-orig")), url)

    preferred = [lang.strip() for lang in (os.getenv("YOUTUBE_TRANSCRIPT_PREFERRED_LANGS") or "en,en-US").split(",")]
    wanted = [lang.lower().split("-")[0] for lang in (*preferred, str(info.get("language") or "")) if lang]

    def rank(track: tuple[str, str]) -> tuple[int, int, bool]:
        source, lang = track
        base = lang.lower().split("-")[0]
        return (wanted.index(base) if base in wanted else len(wanted), sources.index(source), lang not in preferred)

    return [(*track, tracks[track]) for track in sorted(tracks, key=rank)]


def _words(body: str) -> str:
    """The text of a json3 caption file."""
    events = json.loads(body).get("events") or []
    lines = ("".join(seg.get("utf8") or "" for seg in event.get("segs") or ()) for event in events)
    return " ".join(html.unescape(" ".join(lines)).split())


async def _fetch_words(url: str, timeout_s: float) -> str:
    """The text of one track, or "" when YouTube does not give it."""
    config = RequestConfig(connect_timeout=min(timeout_s, 3.0), read_timeout=timeout_s, total_timeout=timeout_s, max_retries=0)
    try:
        response = await (await get_http_client()).get(url, config=config)
        if response.status_code == 200 and (text := _words(response.text)):
            return text
        reason = f"HTTP {response.status_code}, no words"
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:  # the last three: not a caption file
        reason = f"{type(exc).__name__} {exc}"
    logger.info("yt.transcript.track_refused reason=%s", reason[:200])
    return ""


def _cache_path(video_id: str) -> Path:
    return _CACHE_DIR / f"{video_id}.json"


def _load_cache(video_id: str) -> YouTubeTranscriptResult | None:
    try:
        result = YouTubeTranscriptResult(**json.loads(_cache_path(video_id).read_text(encoding="utf-8")))
        fresh = time.time() - result.cached_at <= get_int("YOUTUBE_TRANSCRIPT_CACHE_TTL_S", 86400)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError) as exc:
        logger.debug(f"Failed to load YouTube transcript cache: {exc}")
        return None
    return replace(result, cache_hit=True) if fresh and result.text else None


def _store_cache(result: YouTubeTranscriptResult) -> None:
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _cache_path(result.video_id).write_text(json.dumps(asdict(result)), encoding="utf-8")
    except OSError as exc:
        logger.debug(f"Failed to write YouTube transcript cache: {exc}")


async def resolve_youtube_transcript(url: str, force_refresh: bool = False) -> YouTubeTranscriptResult | None:
    """The captions of a YouTube video; None when it has none in its own words."""
    video_id = extract_youtube_video_id(url)
    if not video_id:
        return None
    if not force_refresh and (cached := _load_cache(video_id)):
        return cached

    timeout_s = get_float("YOUTUBE_TRANSCRIPT_TIMEOUT_S", 8.0)
    info = await _run_ytdlp_probe(video_id, timeout_s=get_float("YOUTUBE_TRANSCRIPT_YTDLP_TIMEOUT_S", 12.0))
    if not info:
        return None

    deadline = time.monotonic() + timeout_s
    for source, language, link in _caption_tracks(info)[:_MAX_TRACKS]:
        left = deadline - time.monotonic()
        text = await _fetch_words(link, left) if left > 0 else ""
        if not text:
            continue
        max_chars = get_int("YOUTUBE_TRANSCRIPT_MAX_CHARS", 120000)
        if 0 < max_chars < len(text):
            text = text[:max_chars].rstrip() + "..."
        result = YouTubeTranscriptResult(
            video_id=video_id,
            url=url,
            text=text,
            title=str(info.get("title") or "Unknown Title"),
            uploader=str(info.get("uploader") or info.get("channel") or "Unknown"),
            duration_s=float(info.get("duration") or 0.0),
            source=f"ytdlp_{source}",
            language=language,
            cached_at=time.time(),
        )
        _store_cache(result)
        return result
    return None
