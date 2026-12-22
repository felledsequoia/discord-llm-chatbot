"""Helpers for canonical STT payload shaping."""

from __future__ import annotations

from typing import Any


def _mmss(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 60}:{total % 60:02d}"


def partial_transcript_note(clip_s: float, full_s: float) -> str:
    """Tell the model the transcript covers only the start of the media. [REH]"""
    return f"[Partial transcript: only the first {_mmss(clip_s)} of this {_mmss(full_s)} video was transcribed. Do not guess what the rest says.]"


def build_url_transcript_result(
    *,
    transcript: Any,
    download: Any,
    pre: Any,
    atempo_factor: float,
) -> dict[str, Any]:
    """Build canonical STT payload for yt-dlp/ffmpeg/whisper URL path."""
    metadata = download.metadata
    clipped_from = float(getattr(metadata, "clipped_from_s", 0.0) or 0.0)
    text = transcript.text
    if clipped_from and text:
        text = f"{partial_transcript_note(metadata.duration_seconds, clipped_from)}\n{text}"
    return {
        "transcription": text,
        "partial": transcript.aborted,
        "abort_reason": transcript.abort_reason or "",
        "confidence": transcript.confidence,
        "confidence_status": transcript.confidence_status,
        "language": transcript.language_detected,
        "language_confidence": transcript.language_confidence,
        "metadata": {
            "source": metadata.source_type,
            "url": metadata.url,
            "title": metadata.title,
            "uploader": metadata.uploader,
            "upload_date": metadata.upload_date,
            "original_duration_s": metadata.duration_seconds,
            "clipped_from_s": clipped_from,
            "processed_duration_s": pre.duration_out,
            "speedup_factor": atempo_factor if pre.atempo_applied else 1.0,
            "cache_hit": download.cache_hit or transcript.cache_hit,
            "timestamp": download.timestamp.isoformat(),
            "demux_fallback": bool(getattr(download, "demux_fallback", False)),
        },
    }
