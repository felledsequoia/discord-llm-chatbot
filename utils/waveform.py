"""The bars that Discord draws for a voice message."""

from __future__ import annotations

import base64
import math
import subprocess
import wave
from pathlib import Path
from typing import Any

# Discord's documentation: at most one datapoint per 100 milliseconds, and no more than 256. [CMV]
_SECONDS_PER_BAR = 0.1
_MAX_BARS = 256
_DECODE_RATE = 8000


def _decode(path: Path) -> tuple[Any, int]:
    """The sound as mono samples, and how many of them make a second."""
    import numpy as np

    try:
        with wave.open(str(path), "rb") as wav:
            if wav.getsampwidth() == 2:
                channels = wav.getnchannels()
                samples = np.frombuffer(wav.readframes(wav.getnframes()), "<i2").astype(np.float32)
                return samples[: len(samples) // channels * channels].reshape(-1, channels).mean(axis=1), wav.getframerate()
    except (wave.Error, EOFError):  # OGG, or a WAV with other samples
        pass
    from bot.stt_pipeline.ffmpeg_runtime import resolve_ffmpeg_bin

    cmd = [resolve_ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-i", str(path), "-f", "s16le", "-ac", "1", "-ar", str(_DECODE_RATE), "-"]
    raw = subprocess.run(cmd, capture_output=True, timeout=30, check=True).stdout
    return np.frombuffer(raw, "<i2").astype(np.float32), _DECODE_RATE


def compute_waveform_b64(audio_path: str | Path) -> str:
    """How loud each part of a WAV or OGG file is, the loudest part being 255, as Discord wants it. [IV]"""
    import numpy as np

    path = Path(audio_path)
    if not path.exists():
        raise FileNotFoundError(f"Audio file not found: {path}")
    try:
        samples, rate = _decode(path)
    except (OSError, RuntimeError, subprocess.SubprocessError):  # RuntimeError: there is no ffmpeg
        return base64.b64encode(bytes([128] * _MAX_BARS)).decode("ascii")  # flat bars, but still a voice message [REH]

    count = min(_MAX_BARS, max(1, math.ceil(len(samples) / rate / _SECONDS_PER_BAR)))
    loudness = np.array([np.sqrt(np.mean(part**2)) if len(part) else 0.0 for part in np.array_split(samples, count)])
    bars = np.rint(255 * loudness / max(loudness.max(), 1.0)).astype(np.uint8)
    return base64.b64encode(bars.tobytes()).decode("ascii")
