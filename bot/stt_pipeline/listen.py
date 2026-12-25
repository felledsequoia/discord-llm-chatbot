"""The process that writes down speech: a path comes in, words go out, each as a line of JSON.

NVIDIA's Parakeet hears 25 European languages. It got 1 to 4 of 100 words wrong where Whisper base
got 8 to 41 wrong on the same recordings, and a voice note takes it 2 s on the NAS instead of 5 s.
Whisper is kept for the languages Parakeet does not know.

A process of its own, because the models take 1 to 2 GB: when it ends, all of that is free again,
and meanwhile the bot has its processor time to itself. helper.py is the other end. [PA][RM]
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
from contextlib import suppress
from statistics import fmean
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Iterator

_PARAKEET = "nemo-parakeet-tdt-0.6b-v3"
_PARAKEET_REVISION = "14bad591109f9512ad41f964d38c55b3c5d4a67e"
_PARAKEET_KNOWS = frozenset("bg cs da de el en es et fi fr hr hu it lt lv mt nl pl pt ro ru sk sl sv uk".split())
_WHISPER = "small"  # base gets 18 of 100 letters wrong in the other languages, small 11
_THREADS = max(1, min(4, (os.cpu_count() or 2) // 2))  # more did not help on the NAS

_RATE = 16_000
_DECODE_LIMIT_S = 120.0
_PIECE_S = 28.0
# Played faster, a recording takes less time and loses nothing: 2.9 of 100 words wrong at 1.5,
# 3.0 at 1.0, 4.0 at 1.75. A short one is quick anyway, and does lose a little.
_TEMPO = 1.5
_FASTER_FROM_S = 30.0
# Mean log-probability of Parakeet's words. Speech it knows stays above -0.1, with noise as loud as
# the voice above -0.21. Languages it does not know give -0.15 to -1.1, or no words at all.
_SURE = -0.12
_CLEAR = -0.35
_WHISPER_CLEAR = -0.8
_LANGUAGE_LIKELY = 0.5


class SoundError(Exception):
    """There is nothing to listen to in this file."""


def _ffmpeg(ffmpeg: str, *arguments: str, sound: bytes | None = None) -> tuple[np.ndarray, str]:
    """Samples that ffmpeg made, and its complaints."""
    command = [ffmpeg, "-v", "error", *arguments, "-ac", "1", "-ar", str(_RATE), "-f", "s16le", "-"]
    run = subprocess.run(command, input=sound or b"", capture_output=True, timeout=_DECODE_LIMIT_S, check=False)
    return np.frombuffer(run.stdout[: len(run.stdout) // 2 * 2], np.int16), run.stderr.decode(errors="replace").strip()


def _decode(ffmpeg: str, path: str, longest_s: str) -> np.ndarray:
    """The sound in a file, from its start. What comes before a damaged spot counts too."""
    # Only this file: a playlist with a media name could point ffmpeg anywhere. [SFT]
    samples, complaints = _ffmpeg(ffmpeg, "-protocol_whitelist", "file", "-i", path, "-map", "0:a:0", "-t", longest_s)
    if not len(samples):
        raise SoundError("no sound" if not complaints or "matches no streams" in complaints else complaints.replace(path, "the file")[-300:])
    return samples


def _pieces(sound: np.ndarray) -> list[tuple[int, int, bool]]:
    """Start and end of the parts to write down, cut in pauses, and whether a voice was found there."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    # Turned up first: below a hundredth of full volume, voices were not found any more.
    loud = sound / max(1.0, float(np.abs(sound).max()))
    voices = get_speech_timestamps(loud, VadOptions(min_silence_duration_ms=300, speech_pad_ms=200, max_speech_duration_s=_PIECE_S))
    longest = int(_PIECE_S * _RATE)
    if len(sound) <= longest:
        return [(0, len(sound), bool(voices))]
    pieces: list[tuple[int, int, bool]] = []
    for voice in voices:
        if pieces and voice["end"] - pieces[-1][0] <= longest:
            pieces[-1] = (pieces[-1][0], voice["end"], True)
        else:
            pieces.append((voice["start"], voice["end"], True))
    return pieces


class Listener:
    """Both models. Whisper is loaded when a language needs it."""

    def __init__(self, ffmpeg: str, longest_s: str) -> None:
        self._ffmpeg = ffmpeg
        self._longest_s = longest_s
        self._parakeet = _load_parakeet()
        self._whisper: Any = None

    def write_down(self, path: str) -> Iterator[dict[str, Any]]:
        """How long the sound is, then the words, piece by piece."""
        original = sound = _decode(self._ffmpeg, path, self._longest_s)
        seconds, tempo = len(original) / _RATE, 1.0
        if seconds > _FASTER_FROM_S:
            tempo = _TEMPO
            sound, _ = _ffmpeg(self._ffmpeg, "-f", "s16le", "-ar", str(_RATE), "-ac", "1", "-i", "-", "-af", f"atempo={tempo}", sound=original.tobytes())
        yield {"seconds": round(seconds, 2), "tempo": tempo}
        language = ""
        for start, end, voice in _pieces(sound.astype(np.float32)):
            text, sureness = self._parakeet_hears(sound[start:end])
            clear = sureness >= _CLEAR
            if sureness < _SURE:
                if not voice:
                    continue
                piece = original[int(start * tempo) : int(end * tempo)]  # Whisper slips when it goes faster
                language = language or self._language_parakeet_does_not_know(piece)
                if language:
                    text, sureness = self._whisper_hears(piece, language)
                    clear = sureness >= _WHISPER_CLEAR
            yield {"text": text, "until": round(end / _RATE * tempo, 2), "sureness": round(sureness, 3), "clear": clear, "language": language}

    def _parakeet_hears(self, piece: np.ndarray) -> tuple[str, float]:
        heard = self._parakeet.recognize(_as_float(piece), sample_rate=_RATE)
        return heard.text.strip(), fmean(heard.logprobs) if heard.logprobs else -9.0

    def _language_parakeet_does_not_know(self, piece: np.ndarray) -> str:
        if self._whisper is None:
            self._whisper = _load_whisper()
        language, likely, _ = self._whisper.detect_language(_as_float(piece))
        return language if likely >= _LANGUAGE_LIKELY and language not in _PARAKEET_KNOWS else ""

    def _whisper_hears(self, piece: np.ndarray, language: str) -> tuple[str, float]:
        found, _ = self._whisper.transcribe(_as_float(piece), language=language, beam_size=1, temperature=(0.0, 0.4), condition_on_previous_text=False)
        kept = [part for part in found if part.compression_ratio <= 2.4]  # above that it repeats itself
        return " ".join(part.text.strip() for part in kept), fmean(part.avg_logprob for part in kept) if kept else -9.0


def _as_float(samples: np.ndarray) -> np.ndarray:
    return samples.astype(np.float32) / 32768


def _load_parakeet() -> Any:
    import onnx_asr
    import onnxruntime

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = _THREADS
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False  # 330 MB less, and as quick
    return onnx_asr.load_model(
        _PARAKEET,
        quantization="int8",
        revision=_PARAKEET_REVISION,
        sess_options=options,
        providers=["CPUExecutionProvider"],
    ).with_timestamps()


def _load_whisper() -> Any:
    from faster_whisper import WhisperModel

    try:
        return WhisperModel(_WHISPER, device="cpu", compute_type="int8", cpu_threads=_THREADS, local_files_only=True)
    except Exception:  # noqa: BLE001 - not here yet, or only in part, which fails in many ways
        return WhisperModel(_WHISPER, device="cpu", compute_type="int8", cpu_threads=_THREADS)


def main() -> None:
    """Listen to one file after the other, until there was none for a while or the bot is gone."""
    ffmpeg, longest_s, idle_s = sys.argv[1], sys.argv[2], float(sys.argv[3])
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)  # what libraries print must not get between the answers
    with suppress(OSError):
        os.nice(5)
    listener = Listener(ffmpeg, longest_s)
    while select.select([sys.stdin], [], [], idle_s or None)[0] and (request := sys.stdin.readline()):
        try:
            for part in listener.write_down(json.loads(request)):
                answers.write(json.dumps(part) + "\n")
            answers.write('{"done": true}\n')
        except (SoundError, subprocess.TimeoutExpired) as exc:
            answers.write(json.dumps({"error": str(exc)}) + "\n")


if __name__ == "__main__":
    main()
