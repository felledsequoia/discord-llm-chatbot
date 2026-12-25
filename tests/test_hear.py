"""From a recording or a link to the words the model gets."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from bot import hear
from bot.exceptions import InferenceError
from bot.stt_pipeline.helper import Heard
from bot.time_budget import clear_deadline, set_deadline
from bot.video_ingest import DownloadedAudio, VideoIngestError, VideoMetadata
from bot.youtube_transcript import YouTubeTranscriptResult

LINK = "https://x.com/someone/status/1"
YOUTUBE = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


class Speech:
    """Stands for the speech process."""

    def __init__(self, heard: Heard) -> None:
        self.heard, self.asked, self.woken = heard, [], 0

    def wake(self) -> None:
        self.woken += 1

    async def write_down(self, path, limit_s):
        self.asked.append((path, limit_s))
        await asyncio.sleep(0)
        if isinstance(self.heard, Exception):
            raise self.heard
        return self.heard


@pytest.fixture
def speech(monkeypatch, tmp_path) -> Speech:
    monkeypatch.setattr(hear, "_KEPT", tmp_path / "kept")
    monkeypatch.setattr(hear, "speech", Speech(Heard(seconds=20.0, until=19.0, words=["Hello", "there."])))
    return hear.speech


@pytest.fixture
def video(monkeypatch, tmp_path) -> DownloadedAudio:
    """What the download of any link gives. Its *asked* counts them."""
    about = VideoMetadata(url=LINK, title="A clip", duration_seconds=20.0, uploader="someone", upload_date="", source_type="twitter")
    found = DownloadedAudio(tmp_path / "clip.mp4", about, "key", "0", LINK, None, False, "mp4", datetime.now(UTC))
    found.asked = []

    async def fetch(url, force_refresh=False):
        found.asked.append((url, force_refresh))
        await asyncio.sleep(0)
        return found

    monkeypatch.setattr(hear, "fetch_and_prepare_url_audio", fetch)
    return found


def _attachment(content: bytes = b"sound", name: str = "voice-message.ogg", number: int = 7) -> SimpleNamespace:
    async def save(path) -> None:
        path.write_bytes(content)

    return SimpleNamespace(id=number, filename=name, save=save)


async def test_an_attachment_is_listened_to_once(speech) -> None:
    assert await hear.hear_infer(_attachment()) == "Hello there."
    assert await hear.hear_infer(_attachment()) == "Hello there."

    ((path, _),) = speech.asked
    assert path.suffix == ".ogg"
    assert not path.exists()  # the copy is gone again
    assert speech.woken == 1


async def test_the_same_recording_under_another_name(speech, tmp_path) -> None:
    for name in ("a.ogg", "b.ogg"):
        (tmp_path / name).write_bytes(b"the same sound")
        assert await hear.hear_infer(tmp_path / name) == "Hello there."
    assert len(speech.asked) == 1


async def test_two_who_ask_at_the_same_time_share_the_work(speech, video) -> None:
    results = await asyncio.gather(hear.hear_infer_from_url(LINK), hear.hear_infer_from_url(LINK))
    assert [result["transcription"] for result in results] == ["Hello there."] * 2
    assert (len(speech.asked), len(video.asked)) == (1, 1)


async def test_nobody_speaking_is_a_result(speech) -> None:
    speech.heard = Heard(seconds=20.0)
    assert await hear.hear_infer(_attachment()) == ""
    assert await hear.hear_infer(_attachment()) == ""
    assert len(speech.asked) == 1


async def test_half_a_transcript_is_marked_and_not_kept(speech) -> None:
    speech.heard = Heard(seconds=600.0, until=83.0, words=["The start"], cut_short=True)
    text = await hear.hear_infer(_attachment())
    assert text == "[Partial transcript: only the first 1:23 of this 10:00 recording was transcribed. Do not guess what the rest says.]\nThe start"

    speech.heard = Heard(seconds=600.0, until=590.0, words=["All of it"])
    assert await hear.hear_infer(_attachment()) == "All of it"


async def test_out_of_time_without_a_word(speech, video) -> None:
    """For an attachment that is a message to show; the router has its own for links."""
    speech.heard = TimeoutError()
    with pytest.raises(InferenceError, match="no time left"):
        await hear.hear_infer(_attachment())
    with pytest.raises(TimeoutError):
        await hear.hear_infer_from_url(LINK)


async def test_a_full_disk_does_not_lose_the_transcript(speech, video, monkeypatch) -> None:
    def full(*_args) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(hear, "write_text_atomic", full)
    assert await hear.hear_infer(_attachment()) == "Hello there."
    assert (await hear.hear_infer_from_url(LINK))["transcription"] == "Hello there."


async def test_a_damaged_kept_file_is_as_good_as_none(speech) -> None:
    await hear.hear_infer(_attachment())
    (kept,) = hear._KEPT.iterdir()
    kept.write_text('{"cut off')
    assert await hear.hear_infer(_attachment()) == "Hello there."


async def test_what_is_known_about_a_link(speech, video) -> None:
    result = await hear.hear_infer_from_url(LINK)
    about = result["metadata"]
    assert (result["partial"], result["confidence_status"]) == (False, "high")
    assert (about["source"], about["title"], about["uploader"], about["original_duration_s"]) == ("twitter", "A clip", "someone", 20.0)
    assert about["media_path"] == str(video.raw_path)
    assert "media_url" not in about and not about["cache_hit"]

    again = await hear.hear_infer_from_url(LINK)
    assert again["metadata"]["cache_hit"]
    assert (await hear.hear_infer_from_url(LINK, True))["metadata"]["cache_hit"] is False
    assert video.asked == [(LINK, False), (LINK, True)]


async def test_a_picture_comes_from_the_address_when_only_sound_was_fetched(speech, video) -> None:
    video.still_source = "https://video.twimg.com/a.mp4"
    about = (await hear.hear_infer_from_url(LINK))["metadata"]
    assert about["media_url"] == "https://video.twimg.com/a.mp4"
    assert "media_path" not in about


@pytest.mark.parametrize(("unclear", "status"), [(0, "high"), (3, "high"), (9, "low")])
async def test_mostly_unclear_speech_is_said_to_be(speech, video, unclear, status) -> None:
    speech.heard.unclear = unclear
    assert (await hear.hear_infer_from_url(LINK))["confidence_status"] == status


async def test_the_start_of_a_long_video(speech, video) -> None:
    """Only its first ten minutes are fetched."""
    video.metadata.clipped_from_s, video.metadata.duration_seconds = 1469.0, 600.0
    speech.heard = Heard(seconds=600.0, until=598.0, words=["The start"])
    result = await hear.hear_infer_from_url(LINK)
    assert result["transcription"].startswith("[Partial transcript: only the first 10:00 of this 24:29 recording")


async def test_more_than_an_hour(speech) -> None:
    """What comes after the first hour is not even decoded, so how long it is stays unknown."""
    speech.heard = Heard(seconds=float(hear.LONGEST_S), until=3590.0, words=["The start"])
    assert (await hear.hear_infer(_attachment())).startswith("[Partial transcript: only the first 60:00 of this longer recording")


async def test_a_download_that_fails_says_why(speech, monkeypatch) -> None:
    async def fail(*_args, **_options):
        raise VideoIngestError("This video is private.")

    monkeypatch.setattr(hear, "fetch_and_prepare_url_audio", fail)
    with pytest.raises(InferenceError, match="This video is private"):
        await hear.hear_infer_from_url(LINK)


async def test_the_time_for_listening(speech, video) -> None:
    """As long as the caller allows for such a video, but the model must still get to answer."""
    await hear.hear_infer_from_url(LINK, transcribe_timeout=lambda seconds: seconds * 3)
    token = set_deadline(100.0)
    try:
        await hear.hear_infer_from_url(LINK, True, transcribe_timeout=lambda seconds: seconds * 30)
    finally:
        clear_deadline(token)

    (_, allowed), (_, before_the_deadline) = speech.asked
    assert allowed == 60.0
    assert 70.0 < before_the_deadline <= 75.0


@pytest.fixture
def captions(monkeypatch) -> list:
    """What YouTube shows; an exception in it is raised."""
    answers: list = []

    async def resolve(url, force_refresh=False):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.delenv("YOUTUBE_TRANSCRIPT_FIRST", raising=False)
    monkeypatch.setattr(hear, "resolve_youtube_transcript", resolve)
    return answers


async def test_captions_save_the_download(speech, video, captions) -> None:
    captions.append(YouTubeTranscriptResult("dQw4w9WgXcQ", YOUTUBE, "as shown", "A song", "a band", 212.0, "captions", "en", 0.0))
    result = await hear.hear_infer_from_url(YOUTUBE)
    assert (result["transcription"], result["partial"], result["metadata"]["title"], result["metadata"]["source"]) == ("as shown", False, "A song", "youtube")
    assert not video.asked and not speech.asked


@pytest.mark.parametrize("answer", [None, RuntimeError("YouTube is down")])
async def test_without_captions_the_sound_counts(speech, video, captions, answer) -> None:
    captions.append(answer)
    assert (await hear.hear_infer_from_url(YOUTUBE))["transcription"] == "Hello there."


@pytest.mark.parametrize(("url", "setting"), [("https://www.youtube.com/shorts/dQw4w9WgXcQ", "true"), (YOUTUBE, "false")])
async def test_captions_that_are_not_asked_for(speech, video, captions, monkeypatch, url, setting) -> None:
    monkeypatch.setenv("YOUTUBE_TRANSCRIPT_FIRST", setting)
    assert (await hear.hear_infer_from_url(url))["transcription"] == "Hello there."  # asking would fail: there is no answer
