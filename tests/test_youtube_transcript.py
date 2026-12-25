"""YouTube captions: which track is taken, how often YouTube is asked, and what is kept."""

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from bot import youtube_transcript as yt
from bot import ytdlp_probe_cache

VIDEO = "dQw4w9WgXcQ"
URL = f"https://www.youtube.com/watch?v={VIDEO}"
FORMATS = ("json3", "srv1", "vtt")


def _links(lang: str, tlang: str = "") -> list[dict[str, str]]:
    """The links yt-dlp gives for one language."""
    extra = f"&tlang={tlang}" if tlang else ""
    return [{"ext": ext, "url": f"https://www.youtube.com/api/timedtext?v=x&lang={lang}{extra}&fmt={ext}"} for ext in FORMATS]


def _auto(spoken: str) -> dict[str, list[dict[str, str]]]:
    """Automatic captions as yt-dlp lists them: the spoken words, and a translation into everything."""
    translated = {to: _links(spoken, to) for to in ("ab", "aa", "en", "es", "ja") if to != spoken}
    return {**translated, f"{spoken}-orig": _links(spoken), spoken: _links(spoken)}


class _YouTube:
    """Answers caption requests, and notes them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.info: dict[str, Any] | None = {"title": "T", "uploader": "U", "duration": 60}
        self.asked: list[str] = []
        self.probes = 0
        self.refused: set[str] = set()  # languages answered with HTTP 429
        self.body = {"events": [{"segs": [{"utf8": "never"}, {"utf8": " gonna"}]}, {"segs": [{"utf8": "\n"}]}, {"segs": [{"utf8": "give &amp; take"}]}]}
        for name in ("ALLOW_ASR", "PREFERRED_LANGS", "TIMEOUT_S", "MAX_CHARS", "CACHE_TTL_S"):
            monkeypatch.delenv(f"YOUTUBE_TRANSCRIPT_{name}", raising=False)
        monkeypatch.setattr(yt, "_CACHE_DIR", tmp_path / "transcripts")
        monkeypatch.setattr(yt, "_run_ytdlp_probe", self._probe)
        monkeypatch.setattr(yt, "get_http_client", self._client)

    async def _probe(self, video_id: str, timeout_s: float) -> dict[str, Any] | None:
        self.probes += 1
        return self.info

    async def _client(self) -> SimpleNamespace:
        return SimpleNamespace(get=self._get)

    async def _get(self, url: str, config: Any) -> httpx.Response:
        query = parse_qs(urlparse(url).query)
        lang = query["lang"][0] + (f">{query['tlang'][0]}" if "tlang" in query else "")
        self.asked.append(lang)
        return httpx.Response(429) if lang in self.refused else httpx.Response(200, text=json.dumps(self.body))


@pytest.fixture
def youtube(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _YouTube:
    return _YouTube(monkeypatch, tmp_path)


async def _language(youtube: _YouTube, **info: Any) -> str | None:
    youtube.info = {"title": "T", "uploader": "U", "duration": 60, **info}
    result = await yt.resolve_youtube_transcript(URL, force_refresh=True)
    return result and f"{result.source.removeprefix('ytdlp_')}:{result.language}"


async def test_text_and_details(youtube: _YouTube) -> None:
    youtube.info = {"title": "T", "channel": "C", "duration": 213, "automatic_captions": _auto("en")}
    result = await yt.resolve_youtube_transcript(URL)
    assert result is not None
    assert (result.text, result.title, result.uploader, result.duration_s, result.cache_hit) == ("never gonna give & take", "T", "C", 213.0, False)
    assert youtube.asked == ["en"], "one request is enough"


async def test_a_foreign_video_comes_in_its_own_words(youtube: _YouTube) -> None:
    """Asking for the English translation got HTTP 429, and the next language on the list was Abkhazian."""
    youtube.refused = {"es>en"}
    assert await _language(youtube, language="es", automatic_captions=_auto("es")) == "automatic_captions:es"
    assert youtube.asked == ["es"]


async def test_translations_are_never_asked_for(youtube: _YouTube) -> None:
    youtube.refused = {"es"}
    assert await _language(youtube, language="es", automatic_captions=_auto("es")) is None
    assert youtube.asked == ["es"]


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        ({"subtitles": {"de": _links("de"), "en": _links("en")}, "automatic_captions": _auto("en")}, "subtitles:en"),
        ({"subtitles": {"en-GB": _links("en-GB")}, "automatic_captions": _auto("en")}, "subtitles:en-GB"),
        # The German subtitles of an English video are a translation; what was said comes first.
        ({"language": "en", "subtitles": {"de": _links("de")}, "automatic_captions": _auto("en")}, "automatic_captions:en"),
        ({"language": "ja", "subtitles": {"de": _links("de"), "ja": _links("ja")}}, "subtitles:ja"),
        ({"language": "en-US", "automatic_captions": {**_auto("fr"), **_auto("en")}}, "automatic_captions:en"),
        ({"subtitles": {"enm": _links("enm"), "en": _links("en")}}, "subtitles:en"),
        ({"subtitles": {"live_chat": [{"ext": "json", "url": "https://www.youtube.com/live_chat"}]}}, None),
        ({"subtitles": None, "automatic_captions": None}, None),
    ],
)
async def test_which_track_is_taken(youtube: _YouTube, info: dict[str, Any], expected: str | None) -> None:
    assert await _language(youtube, **info) == expected


async def test_preferred_languages_are_a_setting(youtube: _YouTube, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YOUTUBE_TRANSCRIPT_PREFERRED_LANGS", "pt-BR, de")
    tracks = {"en": _links("en"), "de": _links("de")}
    assert await _language(youtube, subtitles=tracks) == "subtitles:de"
    assert await _language(youtube, subtitles={**tracks, "pt": _links("pt"), "pt-BR": _links("pt-BR")}) == "subtitles:pt-BR"


async def test_automatic_captions_can_be_turned_off(youtube: _YouTube, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YOUTUBE_TRANSCRIPT_ALLOW_ASR", "false")
    assert await _language(youtube, automatic_captions=_auto("en")) is None
    assert youtube.asked == []


async def test_a_refusal_does_not_start_a_flood(youtube: _YouTube) -> None:
    """One video lists up to 8,792 links, and each of them used to be tried."""
    names = [f"x{i}" for i in range(40)]
    youtube.refused = set(names)
    assert await _language(youtube, subtitles={name: _links(name) for name in names}) is None
    assert len(youtube.asked) == yt._MAX_TRACKS


async def test_the_next_track_is_tried(youtube: _YouTube) -> None:
    youtube.refused = {"en"}
    assert await _language(youtube, subtitles={"en": _links("en"), "de": _links("de")}) == "subtitles:de"


async def test_all_tracks_share_one_time_limit(youtube: _YouTube, monkeypatch: pytest.MonkeyPatch) -> None:
    limits: list[float] = []

    async def slow(url: str, timeout_s: float) -> str:
        limits.append(timeout_s)
        clock[0] += 5.0
        return ""

    clock = [100.0]
    monkeypatch.setattr(yt, "_fetch_words", slow)
    monkeypatch.setattr(yt.time, "monotonic", lambda: clock[0])
    assert await _language(youtube, subtitles={name: _links(name) for name in ("en", "de", "fr")}) is None
    assert limits == [8.0, 3.0]


@pytest.mark.parametrize("body", ["", "<html>Sorry</html>", "[]", '{"events": [{"segs": [1]}]}', '{"events": []}'])
async def test_an_answer_that_is_no_caption_file(youtube: _YouTube, body: str) -> None:
    async def get(url: str, config: Any) -> httpx.Response:
        return httpx.Response(200, text=body)

    youtube._get = get  # type: ignore[method-assign]
    assert await _language(youtube, subtitles={"en": _links("en")}) is None


async def test_long_captions_are_cut(youtube: _YouTube, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YOUTUBE_TRANSCRIPT_MAX_CHARS", "6")
    youtube.info = {"subtitles": {"en": _links("en")}}
    result = await yt.resolve_youtube_transcript(URL)
    assert result is not None
    assert result.text == "never..."


async def test_the_second_time_comes_from_disk(youtube: _YouTube) -> None:
    youtube.info = {"title": "T", "subtitles": {"en": _links("en")}}
    first = await yt.resolve_youtube_transcript(URL)
    again = await yt.resolve_youtube_transcript(f"https://youtu.be/{VIDEO}?t=5")
    assert first is not None
    assert again is not None
    assert (again.text, again.cache_hit, youtube.probes) == (first.text, True, 1)
    assert await yt.resolve_youtube_transcript(URL, force_refresh=True)
    assert youtube.probes == 2


@pytest.mark.parametrize(
    ("saved", "used"),
    [
        ({"cached_at": time.time()}, True),  # as written before cache_hit was saved with it
        ({"cached_at": time.time() - 2 * 86400}, False),
        ({"cached_at": time.time(), "text": ""}, False),
        ({"cached_at": time.time(), "unknown": 1}, False),
        (None, False),
    ],
)
async def test_files_saved_earlier(youtube: _YouTube, saved: dict[str, Any] | None, used: bool) -> None:
    fields = {"video_id": VIDEO, "url": URL, "text": "old", "title": "T", "uploader": "U", "duration_s": 1.0, "source": "ytdlp_subtitles", "language": "en"}
    yt._CACHE_DIR.mkdir(parents=True)
    (yt._CACHE_DIR / f"{VIDEO}.json").write_text(json.dumps({**fields, **saved}) if saved else '{"video_id": "dQ')
    youtube.info = {"subtitles": {"en": _links("en")}}
    result = await yt.resolve_youtube_transcript(URL)
    assert result is not None
    assert (result.text == "old") is used


@pytest.mark.parametrize(
    ("url", "video_id"),
    [
        (URL, VIDEO),
        (f"https://YouTube.com/watch?app=desktop&v={VIDEO}&list=PL1", VIDEO),
        (f"https://www.youtube.com:443/watch?v={VIDEO}", VIDEO),
        (f"https://music.youtube.com/watch?v={VIDEO}&si=a", VIDEO),
        (f"https://m.youtube.com/live/{VIDEO}?si=a", VIDEO),
        (f"https://www.youtube.com/shorts/{VIDEO}", VIDEO),
        (f"https://www.youtube.com/embed/{VIDEO}/", VIDEO),
        (f"https://youtu.be/{VIDEO}?t=3", VIDEO),
        ("https://youtu.be/", None),
        ("https://www.youtube.com/watch?v=../../etc/passwd", None),
        ("https://www.youtube.com/@channel/videos", None),
        (f"https://example.com/watch?v={VIDEO}", None),
        ("https://[broken", None),
        ("", None),
    ],
)
def test_video_id(url: str, video_id: str | None) -> None:
    assert yt.extract_youtube_video_id(url) == video_id


def test_shorts() -> None:
    assert yt.is_youtube_shorts(f"https://youtube.com/shorts/{VIDEO}")
    assert not yt.is_youtube_shorts(URL)
    assert not yt.is_youtube_shorts(f"https://example.com/shorts/{VIDEO}")


# --- yt-dlp itself, played by a small script


@pytest.fixture
def ytdlp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    ytdlp_probe_cache.clear()
    for name in ("VIDEO_COOKIES_FROM_BROWSER", "VIDEO_COOKIES_FILE"):
        monkeypatch.delenv(name, raising=False)

    def install(script: str) -> Path:
        program = tmp_path / "yt-dlp"
        program.write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/calls\n{script}\n')
        program.chmod(0o755)
        monkeypatch.setenv("YTDLP_BIN", str(program))
        return tmp_path / "calls"

    yield install
    ytdlp_probe_cache.clear()


async def test_ytdlp_is_asked_once_and_never_for_a_playlist(ytdlp) -> None:
    calls = ytdlp("""echo '{"id": "x", "formats": [{"format_id": "1"}]}'""")
    assert await yt._run_ytdlp_probe(VIDEO, 10) == await yt._run_ytdlp_probe(VIDEO, 10) == {"id": "x", "formats": [{"format_id": "1"}]}
    assert calls.read_text().splitlines() == [f"--dump-single-json --skip-download --no-playlist --quiet --no-warnings --extractor-args youtube:player_skip=js --ignore-no-formats-error -- {URL}"]


@pytest.mark.parametrize("script", ["echo 'ERROR: private' >&2; exit 1", "echo 'not json'", "echo null", "sleep 30"])
async def test_ytdlp_without_an_answer(ytdlp, script: str) -> None:
    ytdlp(script)
    started = time.monotonic()
    assert await yt._run_ytdlp_probe(VIDEO, 1.0) is None
    assert time.monotonic() - started < 10
