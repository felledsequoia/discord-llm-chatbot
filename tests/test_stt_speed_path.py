"""Only the sound of a video is fetched where that is possible, and never too much of it. [PA][REH]"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

import bot.video_ingest as vi
from bot.stt_pipeline import direct_demux

# ------------------------------------------------------- direct demux


def test_demux_cmd_copies_audio_only_with_network_whitelist() -> None:
    cmd = direct_demux.build_demux_cmd("ffmpeg7", "https://video.twimg.com/a.mp4", Path("/c/o.m4a"), "mp4")
    joined = " ".join(cmd)
    assert "-map 0:a:0" in joined and "-c:a copy" in joined and "-vn" in cmd
    assert cmd[cmd.index("-protocol_whitelist") + 1] == "https,http,tcp,tls"
    assert direct_demux.demux_target(".MP4") == ("m4a", "mp4")
    assert direct_demux.demux_target("m4a") is None


def test_stderr_watch_notes_the_first_duration_and_enforces_the_limit() -> None:
    watch = direct_demux._StderrWatch(max_duration_s=600)
    watch.feed("  Duration: 00:03:43.40, start: 0.000000, bitrate: 3411 kb/s")
    watch.feed("  Duration: 00:09:00.00, start: 0")
    assert watch.duration_s == 223.4
    with pytest.raises(direct_demux.MediaTooLongError):
        direct_demux._StderrWatch(max_duration_s=60).feed("Duration: 00:02:00.00,")


async def test_demux_maps_no_audio_stream(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(direct_demux, "find_ffmpeg_bin", lambda: sys.executable)
    code = "import sys; sys.stderr.write('Stream map 0:a:0 matches no streams.\\n'); sys.exit(1)"
    monkeypatch.setattr(direct_demux, "build_demux_cmd", lambda *_a: [sys.executable, "-c", code])
    with pytest.raises(direct_demux.NoAudioTrackError):
        await direct_demux.demux_audio("https://x/a.mp4", tmp_path / "o.m4a", ext="mp4", timeout_s=10)


async def test_demux_success_reports_duration_and_size(monkeypatch, tmp_path: Path) -> None:
    out = tmp_path / "o.m4a"
    monkeypatch.setattr(direct_demux, "find_ffmpeg_bin", lambda: sys.executable)
    code = f"import sys; sys.stderr.write('  Duration: 00:00:12.50, start: 0\\n'); open({str(out)!r}, 'wb').write(b'a' * 100)"
    monkeypatch.setattr(direct_demux, "build_demux_cmd", lambda *_a: [sys.executable, "-c", code])
    result = await direct_demux.demux_audio("https://x/a.mp4", out, ext="mp4", timeout_s=10)
    assert (result.duration_s, result.size) == (12.5, 100)


async def test_direct_video_url_uses_demux_and_sets_still_source(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(vi, "CACHE_DIR", tmp_path / "cache")
    mgr = vi.VideoIngestionManager()
    url = "https://video.twimg.com/amplify_video/1/vid/avc1/2560x1408/HgF.mp4"

    async def fake_demux(media_url, out_path, *, ext, timeout_s, max_duration_s=None, clip_s=None):
        out_path.write_bytes(b"a" * 64)
        return direct_demux.DemuxResult(path=out_path, duration_s=223.4, size=64)

    woken: list[int] = []
    monkeypatch.setattr(vi.speech, "wake", lambda: woken.append(1))
    monkeypatch.setattr(vi, "demux_audio", fake_demux)
    monkeypatch.setattr(vi, "_is_private_hostname", lambda _h: False)
    got = await mgr._direct_media_fallback(original_url=url, media_url=url, parsed=urlparse(url), force_refresh=False, timeout_s=30)
    again = await mgr._direct_media_fallback(original_url=url, media_url=url, parsed=urlparse(url), force_refresh=False, timeout_s=30)
    assert got.raw_path.suffix == ".m4a" and got.still_source == url
    assert got.metadata.duration_seconds == 223.4 and not got.cache_hit
    assert again.cache_hit and again.still_source == url
    assert len(woken) == 2  # the model loads during the download


async def test_direct_video_without_audio_falls_back_to_full_download(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(vi, "CACHE_DIR", tmp_path / "cache")
    mgr = vi.VideoIngestionManager()
    url = "https://video.twimg.com/a/silent.mp4"

    async def no_audio(*_a, **_k):
        raise direct_demux.NoAudioTrackError("matches no streams")

    async def full(_url, ext, _timeout):
        path = tmp_path / f"full.{ext}"
        path.write_bytes(b"v" * 10)
        return path, 10

    monkeypatch.setattr(vi, "demux_audio", no_audio)
    monkeypatch.setattr(vi, "_is_private_hostname", lambda _h: False)
    monkeypatch.setattr(mgr, "_download_direct_media", full)
    got = await mgr._direct_media_fallback(original_url=url, media_url=url, parsed=urlparse(url), force_refresh=False, timeout_s=30)
    assert got.raw_path.suffix == ".mp4" and got.still_source is None


async def test_direct_download_refuses_a_redirect_inside(monkeypatch) -> None:
    """localhost stands for a public host that redirects to an internal one."""
    asked: list[bytes] = []

    async def redirect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        asked.append((await reader.readline()).split()[1])
        writer.write(f"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:{port}/secret\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(redirect, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(vi, "_is_private_hostname", lambda host: host == "127.0.0.1")
    async with server:
        with pytest.raises(vi.VideoIngestError, match="SSRF blocked"):
            await vi.VideoIngestionManager()._download_direct_media(f"http://localhost:{port}/clip.mp4", "mp4", 5)

    assert asked == [b"/clip.mp4"]


# ------------------------------------------------------- budget guardrail


def test_x_stt_timeout_scales_with_real_duration() -> None:
    from bot.router import X_STT_MIN_TIMEOUT_S, Router

    router = Router.__new__(Router)
    router.config = {}
    assert router._x_stt_timeout_for(0) == X_STT_MIN_TIMEOUT_S
    assert router._x_stt_timeout_for(None) == X_STT_MIN_TIMEOUT_S
    # 223 s clip: 223+45 = 268 s, not the 120 s floor the dur=0 path gave.
    assert router._x_stt_timeout_for(223.4) > 250
    router.config = {"X_STT_TIMEOUT_S": "75"}
    assert router._x_stt_timeout_for(223.4) == 75


def test_with_clip_puts_duration_limit_before_output_muxer() -> None:
    cmd = direct_demux.build_demux_cmd("ffmpeg7", "https://video.twimg.com/a.mp4", Path("/c/o.m4a"), "mp4")
    clipped = direct_demux.with_clip(cmd, 600)
    at = clipped.index("-t")
    assert clipped[at + 1] == "600" and clipped[at + 2] == "-f" and clipped[-1] == "/c/o.m4a"


async def test_long_direct_video_is_clipped_not_refused(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(vi, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(vi, "CLIP_LONG_MEDIA", True)
    monkeypatch.setattr(vi, "MAX_DURATION_SECONDS", 600)
    mgr = vi.VideoIngestionManager()
    url = "https://video.twimg.com/amplify_video/2/vid/avc1/1280x720/long.mp4"
    seen: dict = {}

    async def fake_demux(media_url, out_path, *, ext, timeout_s, max_duration_s=None, clip_s=None):
        seen.update(clip_s=clip_s, max_duration_s=max_duration_s)
        out_path.write_bytes(b"a" * 64)
        return direct_demux.DemuxResult(path=out_path, duration_s=1469.4, size=64)

    woken: list[int] = []
    monkeypatch.setattr(vi.speech, "wake", lambda: woken.append(1))
    monkeypatch.setattr(vi, "demux_audio", fake_demux)
    monkeypatch.setattr(vi, "_is_private_hostname", lambda _h: False)
    got = await mgr._direct_media_fallback(original_url=url, media_url=url, parsed=urlparse(url), force_refresh=False, timeout_s=30)
    assert seen == {"clip_s": 600.0, "max_duration_s": None}
    assert got.metadata.duration_seconds == 600.0 and got.metadata.clipped_from_s == 1469.4
    assert woken
