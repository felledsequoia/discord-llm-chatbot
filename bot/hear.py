"""Speech in recordings and videos, written down for the model.

A YouTube video's own captions are taken when it has some. Everything else goes to the speech
process (stt_pipeline/helper.py), which loads its model while the download is still running. [PA]
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from .atomic_json import write_text_atomic
from .exceptions import InferenceError
from .stt_pipeline.helper import LONGEST_S, Heard, speech
from .time_budget import clamp_to_deadline
from .utils.env import get_bool
from .utils.logging import get_logger
from .video_ingest import VideoIngestError, fetch_and_prepare_url_audio
from .youtube_transcript import is_youtube_shorts, resolve_youtube_transcript

if TYPE_CHECKING:
    from collections.abc import Callable

    import discord

logger = get_logger(__name__)

_KEPT = Path("cache/stt_transcripts")  # the janitor clears it after two days
_VERSION = "parakeet-1"  # in the name of all that is kept; a new one is needed when results change
_LONGEST_WAIT_S = 1200.0
_FOR_THE_ANSWER_S = 25.0
_busy: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


async def hear_infer(audio: Path | discord.Attachment) -> str:
    """The words in a recording; "" when nobody speaks."""
    name = await asyncio.to_thread(_fingerprint, audio) if isinstance(audio, Path) else f"attachment-{audio.id}"
    async with _busy.setdefault(name, asyncio.Lock()):
        if (text := _kept(name)) is not None:
            return text
        speech.wake()
        with tempfile.TemporaryDirectory(prefix="hear-") as folder:
            path = audio
            if not isinstance(path, Path):
                path = Path(folder, f"recording{Path(audio.filename).suffix}")
                await audio.save(path)
            try:
                heard = await _listen(path, _LONGEST_WAIT_S)
            except TimeoutError:
                raise InferenceError("There was no time left to listen to this recording.") from None
        text = _for_the_model(heard)
        if not heard.cut_short:
            _keep(name, text)
        return text


async def hear_infer_from_url(url: str, force_refresh: bool = False, *, transcribe_timeout: Callable[[float], float] | None = None) -> dict[str, Any]:
    """The words in the video or recording behind a link, and what is known about it.

    *transcribe_timeout* tells how many seconds listening may take for a recording of a given
    length. When they are over, the words heard until then are the result; TimeoutError if none.
    """
    logger.info("stt.job.start kind=url url=%s force_refresh=%s", url[:120], force_refresh)
    name = f"link-{hashlib.sha256(url.encode()).hexdigest()}"
    async with _busy.setdefault(name, asyncio.Lock()):
        if not force_refresh and (result := _kept(name)):
            result["metadata"]["cache_hit"] = True
            return result
        result = await _from_captions(url, force_refresh) or await _from_sound(url, force_refresh, transcribe_timeout)
        if not result["partial"]:
            _keep(name, result)
        return result


async def _from_captions(url: str, force_refresh: bool) -> dict[str, Any] | None:
    """What YouTube shows as captions. Shorts have hardly ever any, so they are not asked for."""
    if is_youtube_shorts(url) or not get_bool("YOUTUBE_TRANSCRIPT_FIRST", True):
        return None
    started = time.monotonic()
    try:
        found = await resolve_youtube_transcript(url, force_refresh=force_refresh)
    except Exception as exc:  # noqa: BLE001 - the sound is still there to go by [REH]
        logger.warning("stt.captions_failed took_s=%.1f error=%s", time.monotonic() - started, exc)
        return None
    if not found:
        return None
    logger.info("stt.captions language=%s chars=%d took_s=%.1f", found.language, len(found.text), time.monotonic() - started)
    about = {"source": "youtube", "url": url, "title": found.title, "uploader": found.uploader, "original_duration_s": found.duration_s, "cache_hit": found.cache_hit}
    return {"transcription": found.text, "partial": False, "confidence_status": "high", "metadata": {**about, "timestamp": datetime.now(UTC).isoformat()}}


async def _from_sound(url: str, force_refresh: bool, transcribe_timeout: Callable[[float], float] | None) -> dict[str, Any]:
    try:
        download = await fetch_and_prepare_url_audio(url, force_refresh=force_refresh)
    except VideoIngestError as exc:
        raise InferenceError(str(exc)) from exc
    video = download.metadata
    heard = await _listen(download.raw_path, transcribe_timeout(video.duration_seconds) if transcribe_timeout else _LONGEST_WAIT_S)
    return {
        "transcription": _for_the_model(heard, video.clipped_from_s),
        "partial": heard.cut_short,
        "confidence_status": "low" if heard.unclear > len(heard.text) / 2 else "high",
        "metadata": {
            "source": video.source_type,
            "url": video.url,
            "title": video.title,
            "uploader": video.uploader,
            "original_duration_s": video.duration_seconds or heard.seconds,
            "cache_hit": download.cache_hit,
            "timestamp": download.timestamp.isoformat(),
            # For a picture from the video. Where only the sound was fetched, its address. [PA]
            **({"media_url": download.still_source} if download.still_source else {"media_path": str(download.raw_path)}),
        },
    }


async def _listen(path: Path, limit_s: float) -> Heard:
    """What the speech process makes out, in time for the model to still answer."""
    started = time.monotonic()
    limit_s, _ = clamp_to_deadline(limit_s, reserve=_FOR_THE_ANSWER_S)
    heard = await speech.write_down(path, limit_s)
    logger.info(
        "stt.heard sound_s=%.0f took_s=%.1f limit_s=%.0f chars=%d unclear=%d language=%s cut_short=%s",
        heard.seconds, time.monotonic() - started, limit_s, len(heard.text), heard.unclear, heard.language or "-", heard.cut_short,
    )  # fmt: skip
    return heard


def _for_the_model(heard: Heard, full_s: float = 0.0) -> str:
    """The words, and before them how much of the recording is missing."""
    covered = heard.until if heard.cut_short else heard.seconds
    full_s = max(full_s, heard.seconds)
    if not heard.text or (covered > full_s - 1 and full_s < LONGEST_S):
        return heard.text
    length = f"{_mmss(full_s)} " if covered <= full_s - 1 else "longer "
    return f"[Partial transcript: only the first {_mmss(covered)} of this {length}recording was transcribed. Do not guess what the rest says.]\n{heard.text}"


def _mmss(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def _fingerprint(path: Path) -> str:
    with path.open("rb") as file:
        return f"file-{hashlib.file_digest(file, 'sha256').hexdigest()}"


def _kept(name: str) -> Any:
    try:
        return json.loads((_KEPT / f"{name}-{_VERSION}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _keep(name: str, result: Any) -> None:
    try:
        write_text_atomic(_KEPT / f"{name}-{_VERSION}.json", json.dumps(result))
    except OSError as exc:  # a full disk must not cost the transcript [REH]
        logger.warning("stt.not_kept error=%s", exc)
