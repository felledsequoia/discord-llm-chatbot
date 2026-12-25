"""The bars of a voice message follow the sound [IV]."""

import base64
import math
import random
import shutil
import wave
from pathlib import Path

import pytest

from utils.opus import transcode_to_ogg_opus
from utils.waveform import compute_waveform_b64

RATE = 24000


def _wav(path: Path, samples: list[int], *, width: int = 2, channels: int = 1) -> Path:
    with wave.open(str(path), "wb") as f:
        f.setnchannels(channels)
        f.setsampwidth(width)
        f.setframerate(RATE)
        f.writeframes(b"".join((s << 8 * (width - 2)).to_bytes(width, "little", signed=True) for s in samples for _ in range(channels)))
    return path


def _hush(seconds: float) -> list[int]:
    dice = random.Random(1)
    return [dice.randint(-3, 3) for _ in range(int(RATE * seconds))]


def _tone(seconds: float, loud: int = 12000) -> list[int]:
    return [int(loud * math.sin(i / 20)) for i in range(int(RATE * seconds))]


def _bars(path: Path) -> list[int]:
    return list(base64.b64decode(compute_waveform_b64(path)))


@pytest.mark.parametrize("channels", [1, 2])
def test_quiet_parts_have_small_bars(tmp_path: Path, channels: int) -> None:
    """Negative samples were read as huge positive ones, so near silence looked like speech."""
    bars = _bars(_wav(tmp_path / "a.wav", _hush(1) + _tone(1, 6000) + _tone(1) + _hush(1), channels=channels))
    assert len(bars) == 40
    assert max(bars[:10] + bars[30:]) <= 1
    assert all(120 <= bar <= 135 for bar in bars[10:20]), "half as loud, half as high"
    assert all(bar >= 250 for bar in bars[20:30])


@pytest.mark.parametrize(("seconds", "count"), [(0.05, 1), (1, 10), (30, 256)])
def test_one_bar_per_100_ms_and_no_more_than_256(tmp_path: Path, seconds: float, count: int) -> None:
    assert len(_bars(_wav(tmp_path / "a.wav", _tone(seconds)))) == count


@pytest.mark.parametrize("samples", [[], [0] * RATE])
def test_silence(tmp_path: Path, samples: list[int]) -> None:
    assert set(_bars(_wav(tmp_path / "a.wav", samples))) == {0}


def _program(path: Path, script: str) -> str:
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(0o755)
    return str(path)


@pytest.mark.parametrize(
    ("script", "bar"),
    [("exit 1", 128), (None, 128), ("exit 0", 0)],  # broken file, no ffmpeg at all, no sound in it
)
def test_sound_that_cannot_be_read_still_gives_bars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str | None, bar: int) -> None:
    def resolve() -> str:
        if script is None:
            raise RuntimeError("ffmpeg executable not found")
        return _program(tmp_path / "ffmpeg", script)

    monkeypatch.setattr("bot.stt_pipeline.ffmpeg_runtime.resolve_ffmpeg_bin", resolve)
    (tmp_path / "a.ogg").write_bytes(b"OggS but nothing after it")
    assert set(_bars(tmp_path / "a.ogg")) == {bar}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
async def test_other_files_are_decoded_first(tmp_path: Path) -> None:
    sound = _hush(1) + _tone(1)
    ogg = await transcode_to_ogg_opus(_wav(tmp_path / "a.wav", sound))
    for path in (ogg, _wav(tmp_path / "b.wav", sound, width=3)):
        bars = _bars(path)
        assert len(bars) in (20, 21)
        assert max(bars[:9]) < 20
        assert min(bars[11:19]) > 230


async def test_an_encoder_that_hangs_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    program = _program(tmp_path / "ffmpeg", "sleep 30")
    monkeypatch.setattr("bot.stt_pipeline.ffmpeg_runtime.resolve_ffmpeg_bin", lambda: program)
    monkeypatch.setattr("utils.opus._TIMEOUT_S", 0.3)
    with pytest.raises(RuntimeError, match="took longer"):
        await transcode_to_ogg_opus(_wav(tmp_path / "a.wav", _tone(0.1)))
