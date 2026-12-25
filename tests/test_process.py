"""A program that is stopped takes everything it started with it [RM][REH]."""

import asyncio
import os
import time
from pathlib import Path

import pytest

from bot.utils.process import run_program

# Like yt-dlp with its ffmpeg: starts a second program, notes its number, and waits.
_PARENT = 'sleep 60 & echo $! > "$0"; wait'


def _runs(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


async def _child_of(note: Path) -> int:
    for _ in range(200):
        if note.exists() and note.read_text().strip():
            return int(note.read_text())
        await asyncio.sleep(0.02)
    raise AssertionError("the second program never started")


async def _gone(pid: int) -> bool:
    for _ in range(100):
        if not _runs(pid):
            return True
        await asyncio.sleep(0.02)
    return False


async def test_the_result_of_a_program() -> None:
    done = await run_program("sh", "-c", "echo out; echo err >&2; exit 3", timeout_s=10)
    assert done == (3, b"out\n", b"err\n")


async def test_a_timeout_stops_the_programs_it_started(tmp_path: Path) -> None:
    note = tmp_path / "pid"
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        await run_program("sh", "-c", _PARENT, str(note), timeout_s=0.5)
    assert time.monotonic() - started < 10
    assert await _gone(await _child_of(note))


async def test_giving_up_a_message_stops_them_too(tmp_path: Path) -> None:
    note = tmp_path / "pid"
    task = asyncio.create_task(run_program("sh", "-c", _PARENT, str(note), timeout_s=60))
    child = await _child_of(note)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await _gone(child)


async def test_a_child_that_outlives_its_parent_is_found(tmp_path: Path) -> None:
    """The first program is gone already, and the second one still holds the output open."""
    note = tmp_path / "pid"
    with pytest.raises(TimeoutError):
        await run_program("sh", "-c", 'sleep 60 & echo $! > "$0"', str(note), timeout_s=0.5)
    assert await _gone(await _child_of(note))


async def test_a_program_that_does_not_exist() -> None:
    with pytest.raises(FileNotFoundError):
        await run_program(os.fspath(Path("/nowhere/program")), timeout_s=1)
