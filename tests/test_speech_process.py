"""The bot and its speech process, together: a true process running listen.main(), only with made-up ears."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

from bot.exceptions import InferenceError, NoAudioStreamError
from bot.stt_pipeline import helper

# The name of a file says what is heard in it, a word a piece. "wait" takes long, "die" ends the process.
EARS = """
import os, sys, time
from pathlib import Path
import numpy as np
from bot.stt_pipeline import listen

class Heard:
    logprobs = [-0.01]
    def __init__(self, text): self.text = text

class Parakeet:
    def recognize(self, piece, sample_rate):
        word = words[int(round(float(piece[0]) * 32768))]
        if word == "wait": time.sleep(60)
        if word == "die": os._exit(3)
        if word == "secrets": word = " ".join(sorted(name for name in os.environ if "KEY" in name)) or "none"
        return Heard(word)

def decode(ffmpeg, path, longest_s):
    global words
    words = Path(path).stem.split("-")
    if words[0] in ("silent", "broken"):
        raise listen.SoundError({"silent": "no sound", "broken": "Invalid data found in the file"}[words[0]])
    print("a library that prints")
    return np.arange(len(words), dtype=np.int16)

listen._load_parakeet = Parakeet
listen._decode = decode
listen._pieces = lambda sound: [(i, i + 1, True) for i in range(len(sound))]
listen.main()
"""


@pytest.fixture
async def speech(monkeypatch):
    monkeypatch.setattr(helper, "_PROGRAM", (sys.executable, "-c", EARS))
    monkeypatch.setattr(helper, "resolve_ffmpeg_bin", lambda: "ffmpeg")
    started = []
    create = asyncio.create_subprocess_exec

    async def note(*command, **options):
        started.append(await create(*command, **options))
        return started[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", note)
    process = helper.SpeechProcess()
    yield process
    process.stop()
    for each in started:
        await each.wait()


def _gone(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError:
        return True


async def _until(condition, limit_s: float = 10.0) -> None:
    async with asyncio.timeout(limit_s):
        while not condition():
            await asyncio.sleep(0.02)


async def test_one_process_hears_one_recording_after_the_other(speech) -> None:
    first = await speech.write_down(Path("good-morning.ogg"))
    pid = speech._process.pid
    second, third = await asyncio.gather(speech.write_down(Path("how-are-you.ogg")), speech.write_down(Path("fine.ogg")))

    assert (first.text, second.text, third.text) == ("good morning", "how are you", "fine")
    assert not first.cut_short and first.unclear == 0
    assert speech._process.pid == pid


async def test_a_video_without_sound_says_where_it_is(speech) -> None:
    """The router shows the model a picture from it instead."""
    with pytest.raises(NoAudioStreamError) as failure:
        await speech.write_down(Path("/videos/silent.mp4"))

    assert failure.value.media_path == "/videos/silent.mp4"
    assert (await speech.write_down(Path("next.ogg"))).text == "next"


async def test_a_file_that_cannot_be_read_does_not_end_the_process(speech) -> None:
    await speech.write_down(Path("warm.ogg"))
    pid = speech._process.pid
    with pytest.raises(InferenceError, match="could not be read") as failure:
        await speech.write_down(Path("broken.mp3"))

    assert not isinstance(failure.value, NoAudioStreamError)
    assert (await speech.write_down(Path("next.ogg"))).text == "next"
    assert speech._process.pid == pid


async def test_when_time_is_up_the_words_so_far_count(speech) -> None:
    await speech.write_down(Path("warm.ogg"))
    heard = await speech.write_down(Path("the-first-words-wait-never.mp4"), 1.0)

    assert heard.text == "the first words"
    assert heard.cut_short
    assert (await speech.write_down(Path("next.ogg"))).text == "next"  # and nothing is still busy with the old one


async def test_time_up_before_the_first_word(speech) -> None:
    await speech.write_down(Path("warm.ogg"))
    with pytest.raises(TimeoutError):
        await speech.write_down(Path("wait.mp4"), 0.3)


async def test_waiting_for_another_recording_counts_as_well(speech) -> None:
    await speech.write_down(Path("warm.ogg"))
    busy = asyncio.create_task(speech.write_down(Path("wait.mp4")))
    await asyncio.sleep(0.1)
    with pytest.raises(TimeoutError):
        await speech.write_down(Path("next.ogg"), 0.3)

    assert speech.running  # it is the other one's
    busy.cancel()


async def test_called_off_means_the_process_stops(speech) -> None:
    await speech.write_down(Path("warm.ogg"))
    pid = speech._process.pid
    listening = asyncio.create_task(speech.write_down(Path("wait.mp4")))
    await asyncio.sleep(0.1)
    listening.cancel()
    with pytest.raises(asyncio.CancelledError):
        await listening

    await _until(lambda: _gone(pid))
    assert (await speech.write_down(Path("next.ogg"))).text == "next"


async def test_a_process_that_dies_leaves_what_it_heard(speech) -> None:
    heard = await speech.write_down(Path("some-words-die.mp4"))
    assert (heard.text, heard.cut_short) == ("some words", True)

    with pytest.raises(InferenceError, match="broke down"):
        await speech.write_down(Path("die.mp4"))
    assert (await speech.write_down(Path("next.ogg"))).text == "next"


async def test_a_request_that_meets_a_process_just_ending_is_asked_again(speech) -> None:
    await speech.write_down(Path("warm.ogg"))
    os.kill(speech._process.pid, 9)  # the bot has not noticed yet

    assert (await speech.write_down(Path("next.ogg"))).text == "next"


async def test_it_ends_after_a_while_without_work(speech, monkeypatch) -> None:
    """The models take 1 to 2 GB."""
    monkeypatch.setattr(helper, "load_config", lambda: {"MODEL_IDLE_UNLOAD_SECONDS": 0.2})
    await speech.write_down(Path("warm.ogg"))
    assert speech.running
    await _until(lambda: not speech.running)


async def test_zero_idle_seconds_mean_it_stays(speech, monkeypatch) -> None:
    monkeypatch.setattr(helper, "load_config", lambda: {"MODEL_IDLE_UNLOAD_SECONDS": 0})
    await speech.write_down(Path("warm.ogg"))
    await asyncio.sleep(0.3)
    assert speech.running


async def test_it_ends_when_the_bot_is_gone(speech) -> None:
    await speech.write_down(Path("warm.ogg"))
    pid = speech._process.pid
    speech._process.stdin.close()
    await _until(lambda: _gone(pid))


async def test_it_gets_none_of_the_bots_keys(speech, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "not for a process that opens files of strangers")
    assert (await speech.write_down(Path("secrets.ogg"))).text == "none"


async def test_waking_it_early_saves_the_start(speech) -> None:
    speech.wake()
    speech.wake()
    await _until(lambda: speech.running)
    pid = speech._process.pid
    await speech.write_down(Path("warm.ogg"))
    assert speech._process.pid == pid


async def test_a_failed_wake_is_only_a_failure_for_those_who_need_it(speech, monkeypatch, caplog) -> None:
    def missing() -> str:
        raise InferenceError("ffmpeg executable not found")

    monkeypatch.setattr(helper, "resolve_ffmpeg_bin", missing)
    speech.wake()
    await asyncio.sleep(0.1)
    with pytest.raises(InferenceError, match="ffmpeg"):
        await speech.write_down(Path("words.ogg"))
    assert "never retrieved" not in caplog.text


async def test_stopping_takes_what_it_started_along(speech, monkeypatch, tmp_path) -> None:
    """An ffmpeg would go on decoding a video nobody waits for."""
    note = tmp_path / "pid"
    child = f"import subprocess, sys, time; p = subprocess.Popen(['sleep', '60']); open({str(note)!r}, 'w').write(str(p.pid)); time.sleep(60)"
    monkeypatch.setattr(helper, "_PROGRAM", (sys.executable, "-c", child))
    speech.wake()
    await _until(lambda: note.exists() and note.read_text())
    started = time.monotonic()
    speech.stop()
    await _until(lambda: _gone(int(note.read_text())))
    assert time.monotonic() - started < 5
