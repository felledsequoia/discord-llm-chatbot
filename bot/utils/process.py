"""Run another program and leave nothing of it behind. [RM][REH]"""

from __future__ import annotations

import asyncio
import os
import signal
from asyncio.subprocess import DEVNULL, PIPE
from contextlib import suppress
from typing import Any, NamedTuple


class Finished(NamedTuple):
    code: int | None
    output: bytes
    errors: bytes


async def run_program(*command: str, timeout_s: float, **options: Any) -> Finished:
    """The result of a program; TimeoutError when it takes longer than *timeout_s*.

    Out of time or cancelled, it is stopped together with every program it started.
    yt-dlp starts ffmpeg and deno, and an ffmpeg that outlived it went on recording a live
    stream for good, into a file that was already deleted.
    """
    process = await asyncio.create_subprocess_exec(*command, stdin=DEVNULL, stdout=PIPE, stderr=PIPE, start_new_session=True, **options)
    try:
        output, errors = await asyncio.wait_for(process.communicate(), timeout_s)
    except BaseException:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        await process.wait()
        raise
    return Finished(process.returncode, output, errors)
