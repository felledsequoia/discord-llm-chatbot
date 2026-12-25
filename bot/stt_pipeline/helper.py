"""The bot's end of the speech process in listen.py: start it, hand it a file, stop it. [RM][REH]"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from asyncio.subprocess import PIPE, Process
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bot.config import load_config
from bot.exceptions import InferenceError, NoAudioStreamError
from bot.utils.logging import get_logger

from .ffmpeg_runtime import resolve_ffmpeg_bin

logger = get_logger(__name__)

_PROJECT = Path(__file__).resolve().parents[2]
_PROGRAM = (sys.executable, "-m", "bot.stt_pipeline.listen")
LONGEST_S = 3600  # of a recording; it takes the NAS about 11 minutes
_ENV_PASSED_ON = ("PATH", "LD_LIBRARY_PATH", "HOME", "LANG", "TMPDIR", "HTTPS_PROXY", "HF_ENDPOINT")  # and no keys [SFT]
_SILENT_LIMIT_S = 300.0  # for one line: the very first waits until the models are downloaded, 660 MB


@dataclass
class Heard:
    """What was made out in a recording."""

    seconds: float = 0.0
    until: float = 0.0  # how far the words go
    words: list[str] = field(default_factory=list)
    language: str = ""  # only when it is one Parakeet does not know
    unclear: int = 0  # characters that may be wrong
    cut_short: bool = False

    @property
    def text(self) -> str:
        return " ".join(self.words)

    def add(self, answer: dict[str, Any]) -> None:
        self.seconds = answer.get("seconds", self.seconds)
        self.until = answer.get("until", self.until)
        self.language = answer.get("language", self.language)
        if words := answer.get("text"):
            self.words.append(words)
            self.unclear += 0 if answer["clear"] else len(words)


class SpeechProcess:
    """Writes down one recording at a time. It ends by itself when there was no work for a while."""

    def __init__(self) -> None:
        self._process: Process | None = None
        self._starting = asyncio.Lock()
        self._turn = asyncio.Lock()
        self._waking: asyncio.Task[Process] | None = None

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    def wake(self) -> None:
        """Have the model loaded by the time a download is through. [PA]"""
        if not self.running and (self._waking is None or self._waking.done()):
            self._waking = asyncio.create_task(self._start())
            self._waking.add_done_callback(lambda task: task.cancelled() or task.exception())  # whoever needs it tries again

    async def write_down(self, path: Path, limit_s: float | None = None) -> Heard:
        """The words in a file. When the time is up, those that were heard until then.

        Raises:
            NoAudioStreamError: the file has no sound
            InferenceError: the sound cannot be read, or the process broke down
            TimeoutError: time was up before the first word
        """
        heard = Heard()
        try:
            async with asyncio.timeout(limit_s), self._turn:
                await self._listen(path, heard)
        except TimeoutError:
            logger.warning("stt.out_of_time limit_s=%s heard_s=%.0f of_s=%.0f", limit_s, heard.until, heard.seconds)
            if not heard.words:
                raise
            heard.cut_short = True
        return heard

    def stop(self) -> None:
        """End it now, with the ffmpeg it may have started."""
        if self._process is not None and self._process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(self._process.pid, signal.SIGKILL)
        self._process = None

    async def _listen(self, path: Path, heard: Heard) -> None:
        for last_try in (False, True):
            process = await self._start()
            try:
                finished = await self._ask(process, path, heard)
            except InferenceError:
                raise  # its answer, so it is ready for the next one
            except BaseException:
                self.stop()  # called off or stuck: it would go on, and the next recording would wait for it
                raise
            if finished:
                return
            logger.warning("stt.process_ended code=%s heard_s=%.0f", await process.wait(), heard.until)
            if heard.words:
                heard.cut_short = True
                return
            if last_try or heard.seconds:  # otherwise it may have gone idle just as the request came
                raise InferenceError("Speech recognition broke down on this recording.")

    async def _ask(self, process: Process, path: Path, heard: Heard) -> bool:
        """Collect the answers on one file; False when the process ended before the last one."""
        assert process.stdin is not None and process.stdout is not None  # nosec B101 - both are pipes
        with suppress(BrokenPipeError, ConnectionResetError):
            process.stdin.write(json.dumps(str(path.resolve())).encode() + b"\n")
            await process.stdin.drain()
        while line := await asyncio.wait_for(process.stdout.readline(), _SILENT_LIMIT_S):
            answer = json.loads(line)
            if "done" in answer:
                return True
            if reason := answer.get("error"):
                logger.info("stt.no_sound reason=%s", reason)
                raise _sound_error(reason, path)
            heard.add(answer)
        return False

    async def _start(self) -> Process:
        async with self._starting:
            if self._process is None or self._process.returncode is not None:
                ffmpeg = await asyncio.to_thread(resolve_ffmpeg_bin)
                env = {name: os.environ[name] for name in _ENV_PASSED_ON if name in os.environ}
                env |= {"HF_HUB_CACHE": str(_PROJECT / os.getenv("STT_CACHE_DIR", "stt/cache")), "HF_HUB_DISABLE_PROGRESS_BARS": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
                idle_s = str(load_config()["MODEL_IDLE_UNLOAD_SECONDS"])
                self._process = await asyncio.create_subprocess_exec(*_PROGRAM, ffmpeg, str(LONGEST_S), idle_s, stdin=PIPE, stdout=PIPE, cwd=_PROJECT, env=env, start_new_session=True)
                logger.info("stt.process_started pid=%s", self._process.pid)
            return self._process


def _sound_error(reason: str, path: Path) -> InferenceError:
    if reason != "no sound":
        return InferenceError("The sound in this file could not be read. It may be damaged or of an unknown kind.")
    error = NoAudioStreamError("This has no audio stream, so there is nothing to transcribe.")
    error.media_path = str(path)  # the router shows the model a picture from the silent video instead
    return error


speech = SpeechProcess()
