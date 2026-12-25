"""What yt-dlp is asked for the sound of a link, and which sound is taken [PA][REH]."""

import json
from pathlib import Path
from typing import Any

import pytest

from bot import video_ingest, ytdlp_probe_cache
from bot.video_ingest import VideoIngestError, VideoIngestionManager
from bot.youtube_transcript import _run_ytdlp_probe

VIDEO = "dQw4w9WgXcQ"
YOUTUBE = f"https://www.youtube.com/watch?v={VIDEO}"
QUICK = "--extractor-args youtube:player_skip=js"


def _sound(format_id: str, language: str | None = None, preference: int | None = None, abr: float = 50) -> dict[str, Any]:
    url = f"https://cdn.example.com/{format_id}"
    return {"format_id": format_id, "ext": "webm", "vcodec": "none", "acodec": "opus", "abr": abr, "url": url, "language": language, "language_preference": preference}


def _video(format_id: str, sound: str | None, height: int = 360) -> dict[str, Any]:
    return {"format_id": format_id, "ext": "mp4", "vcodec": "avc1", "acodec": sound, "height": height, "url": f"https://cdn.example.com/{format_id}"}


IMAGES = {"format_id": "sb0", "ext": "mhtml", "vcodec": "none", "acodec": "none", "url": "https://cdn.example.com/sb0"}
SILENT = _video("134", "none")


class _YtDlp:
    """yt-dlp played by a small script that notes what it is asked."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.answer("quick", _sound("249"))
        self.answer("full", _sound("249"))
        program = folder / "yt-dlp"
        program.write_text(f"""#!/bin/sh
cd {folder}
echo "$@" >> calls
case "$*" in
  *--dump-*player_skip=js*) cat quick; exit ;;
  *--dump-json*) cat full; exit ;;
  *--load-info-json*) cp "$(echo "$@" | sed 's/.*--load-info-json //')" used ;;
esac
echo x >> tries
[ "$(wc -l < tries)" -gt "$(cat refused)" ] || {{ echo "HTTP Error 403: Forbidden" >&2; exit 1; }}
echo sound > {VIDEO}.webm; echo {folder}/{VIDEO}.webm
""")
        program.chmod(0o755)
        self.refuse(0)

    def answer(self, name: str, *formats: dict[str, Any], **more: Any) -> None:
        extractor = more.pop("extractor_key", "Youtube")
        info = {"id": VIDEO, "extractor_key": extractor, "title": "T", "duration": 19, "formats": list(formats), "automatic_captions": {"en": [1]}, **more}
        (self.folder / name).write_text(json.dumps(info) if formats else "")

    def refuse(self, downloads: int) -> None:
        (self.folder / "refused").write_text(str(downloads))

    @property
    def asked(self) -> list[str]:
        """quick, full, known (links from the answer) or new (asks the site again), in order."""
        kinds = []
        for call in (self.folder / "calls").read_text().splitlines():
            if "--dump-" in call:
                kinds.append("quick" if QUICK in call else "full")
            else:
                kinds.append("known" if "--load-info-json" in call else "new")
        return kinds


@pytest.fixture
def ytdlp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ytdlp_probe_cache.clear()
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    yield _YtDlp(tmp_path)
    ytdlp_probe_cache.clear()


@pytest.fixture
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> VideoIngestionManager:
    monkeypatch.setattr(video_ingest, "CACHE_DIR", tmp_path / "cache")
    return VideoIngestionManager()


async def test_one_question_is_enough(ytdlp: _YtDlp, manager: VideoIngestionManager) -> None:
    ytdlp.answer("quick", _sound("249"), _sound("251", abr=130))
    result = await manager.fetch_and_prepare_url_audio(YOUTUBE, force_refresh=True)
    assert ytdlp.asked == ["quick", "known"]
    assert result.raw_path.read_text() == "sound\n"
    used = json.loads((ytdlp.folder / "used").read_text())
    assert ([f["format_id"] for f in used["formats"]], used["automatic_captions"], used["title"]) == (["249"], {}, "T")


@pytest.mark.parametrize(("refused", "asked"), [(1, ["quick", "known", "new"]), (2, ["quick", "known", "new", "new"])])
async def test_refused_links_are_asked_for_again(ytdlp: _YtDlp, manager: VideoIngestionManager, refused: int, asked: list[str]) -> None:
    ytdlp.refuse(refused)
    assert (await manager.fetch_and_prepare_url_audio(YOUTUBE, force_refresh=True)).raw_path.exists()
    assert ytdlp.asked == asked


async def test_the_third_refusal_is_the_last(ytdlp: _YtDlp, manager: VideoIngestionManager) -> None:
    ytdlp.refuse(9)
    with pytest.raises(VideoIngestError, match="after retries"):
        await manager.fetch_and_prepare_url_audio(YOUTUBE, force_refresh=True)
    assert ytdlp.asked == ["quick", "known", "new", "new"]


@pytest.mark.parametrize("quick", [(), (IMAGES,), (SILENT,)])
async def test_the_full_question_when_the_quick_one_brings_no_sound(ytdlp: _YtDlp, manager: VideoIngestionManager, quick: tuple[dict[str, Any], ...]) -> None:
    ytdlp.answer("quick", *quick)
    assert (await manager.fetch_and_prepare_url_audio(YOUTUBE, force_refresh=True)).raw_path.exists()
    assert ytdlp.asked == ["quick", "full", "known"]


async def test_the_answer_from_the_captions_is_used_if_it_has_sound(ytdlp: _YtDlp, manager: VideoIngestionManager) -> None:
    key = (ytdlp_probe_cache.key_for_youtube_id(VIDEO), ytdlp_probe_cache.NO_COOKIES)
    ytdlp_probe_cache.put(*key, {"id": VIDEO, "formats": [IMAGES]})
    assert (await manager._probe_metadata(YOUTUBE, 10))["title"] == "T"
    assert await manager._probe_metadata(YOUTUBE, 10) == ytdlp_probe_cache.get(*key)
    assert ytdlp.asked == ["quick"]


async def test_the_sound_alone_and_not_with_the_best_picture(ytdlp: _YtDlp, manager: VideoIngestionManager) -> None:
    """Asked for captions, yt-dlp also tells what it would download itself: 1.5 GB for a video of 19 minutes."""
    best = {**_video("401+251", "opus", 2160), "ext": "webm"}
    ytdlp.answer("quick", _sound("249"), _video("401", "none", 2160), requested_downloads=[best])
    await _run_ytdlp_probe(VIDEO, 10)
    result = await manager.fetch_and_prepare_url_audio(YOUTUBE, force_refresh=True)
    assert (result.format_id, ytdlp.asked) == ("249", ["quick", "known"])


async def test_a_podcast_with_one_address_and_no_formats(ytdlp: _YtDlp, manager: VideoIngestionManager) -> None:
    podcast = {"id": VIDEO, "extractor_key": "AudioBoom", "title": "T", "duration": 19, "format_id": "0", "ext": "webm", "url": "https://cdn.example.com/a.mp3"}
    (ytdlp.folder / "full").write_text(json.dumps(podcast))
    result = await manager.fetch_and_prepare_url_audio("https://audioboom.com/posts/1-a", force_refresh=True)
    assert (result.raw_path.read_text(), ytdlp.asked) == ("sound\n", ["full", "known"])
    assert [f["url"] for f in json.loads((ytdlp.folder / "used").read_text())["formats"]] == [podcast["url"]]


@pytest.mark.parametrize(
    ("formats", "taken"),
    [
        ([_video("small", None), _video("big", None, 720)], "small"),  # as streamable.com, which does not say if there is sound
        ([_video("maybe", None, 144), _video("sure", "aac", 720), SILENT], "sure"),
        ([SILENT, _video("maybe", None, 720)], "maybe"),
        ([_video("135", "none", 480), SILENT, IMAGES], "134"),  # no sound anywhere: good for a picture
    ],
)
def test_a_video_when_there_is_no_sound_track(manager: VideoIngestionManager, formats: list[dict[str, Any]], taken: str) -> None:
    assert manager._select_audio_format({"formats": formats}, YOUTUBE)[0]["format_id"] == taken


async def test_of_a_set_only_the_first(ytdlp: _YtDlp, manager: VideoIngestionManager) -> None:
    """yt-dlp would write a line for each track, which together are no JSON, and fetch them all."""
    ytdlp.refuse(1)
    await manager.fetch_and_prepare_url_audio("https://soundcloud.com/a/sets/b", force_refresh=True)
    calls = (ytdlp.folder / "calls").read_text().splitlines()
    assert len(calls) > 2
    assert all("--playlist-items 1 " in call for call in calls)


async def test_a_page_without_a_video(ytdlp: _YtDlp, manager: VideoIngestionManager) -> None:
    ytdlp.answer("full")
    with pytest.raises(VideoIngestError, match="no video on this page"):
        await manager.fetch_and_prepare_url_audio("https://www.cnn.com/2026/12/01/politics/a", force_refresh=True)


@pytest.mark.parametrize(
    ("url", "extractor"),
    [
        ("https://clips.twitch.tv/FaintLightGullWholeWheat", "TwitchClips"),
        ("https://www.twitch.tv/videos/1", "TwitchVod"),
        ("https://www.reddit.com/r/a/comments/1abc/b/", "Youtube"),
    ],
)
async def test_a_site_has_several_names_and_a_post_may_show_a_video_from_elsewhere(ytdlp: _YtDlp, manager: VideoIngestionManager, url: str, extractor: str) -> None:
    ytdlp.answer("full", _sound("audio"), extractor_key=extractor)
    assert (await manager.fetch_and_prepare_url_audio(url, force_refresh=True)).format_id == "audio"


async def test_a_post_that_links_to_a_page_has_no_video(ytdlp: _YtDlp, manager: VideoIngestionManager) -> None:
    ytdlp.answer("full", _sound("audio"), extractor_key="Generic")
    with pytest.raises(VideoIngestError, match="only a link to a page"):
        await manager.fetch_and_prepare_url_audio("https://x.com/a/status/1", force_refresh=True)


async def test_a_link_to_a_file_is_a_video(ytdlp: _YtDlp, manager: VideoIngestionManager) -> None:
    ytdlp.answer("full", _sound("audio"), extractor_key="Generic", direct=True)
    assert (await manager.fetch_and_prepare_url_audio("https://v.redd.it/abc/DASH_720?source=fallback", force_refresh=True)).format_id == "audio"


def test_pictures_are_no_sound(manager: VideoIngestionManager) -> None:
    with pytest.raises(VideoIngestError, match="No audio-capable formats"):
        manager._select_audio_format({"formats": [IMAGES]}, YOUTUBE)


def test_the_smallest_of_equal_sounds(manager: VideoIngestionManager) -> None:
    formats = [_sound("a", abr=60), _sound("b", abr=50), _sound("c", abr=130)]
    assert manager._select_audio_format({"formats": formats}, YOUTUBE)[0]["format_id"] == "b"


async def test_other_sites_are_asked_as_always(ytdlp: _YtDlp, manager: VideoIngestionManager) -> None:
    ytdlp.answer("full", _sound("hls-audio-32000"), extractor_key="Twitter")
    assert (await manager._probe_metadata("https://x.com/a/status/1", 10))["extractor_key"] == "Twitter"
    assert ytdlp.asked == ["full"]


@pytest.mark.parametrize(
    ("formats", "taken"),
    [
        # As YouTube lists a dubbed video: every dub is as small as the original, and comes first.
        ([_sound("249-0", "de", -1), _sound("249-1", "fa", -1), _sound("249-51", "en-US", 10), _sound("251-51", "en-US", 10, 130)], "249-51"),
        ([_sound("249-0", "de", -1, 40), _sound("251-1", "en", 10, 130)], "251-1"),
        ([_sound("a", "en", -10), _sound("b")], "b"),  # a description for the blind
        ([IMAGES, _sound("a", "en", -10)], "a"),
    ],
)
def test_the_original_sound_and_not_a_dub(manager: VideoIngestionManager, formats: list[dict[str, Any]], taken: str) -> None:
    assert manager._select_audio_format({"formats": formats}, YOUTUBE)[0]["format_id"] == taken
    with_picture = [{**f, "vcodec": "avc1", "height": 360} for f in formats]
    assert manager._select_audio_format({"formats": with_picture}, YOUTUBE)[0]["format_id"] == taken
