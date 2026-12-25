# Speech in Videos, Links and Voice Messages

The model never hears sound. It gets the words, written down by the bot on its own machine; no recording is sent anywhere.

## The way of a recording

```
link ──> captions? ── yes ──────────────────────────> words
           │ no
           └──> download only the sound ──┐
voice message, audio or video file ───────┴──> speech process ──> words
```

1. **Captions** (`bot/youtube_transcript.py`): a YouTube video's own captions are taken, at any length. Shorts are not asked for any, they hardly ever have them.
2. **Download** (`bot/video_ingest.py`): yt-dlp fetches the sound track. From a plain video address (`.mp4`, `.mov`, `.webm`) ffmpeg copies only the sound, so a 95 MB clip costs 3.6 MB.
3. **Speech process** (`bot/stt_pipeline/listen.py`, started by `helper.py`): writes the words down, piece by piece.
4. **Result** (`bot/hear.py`): the words, what is known about the video, and a note when something is missing.

`SUPPORTED_PATTERNS` in `bot/video_ingest.py` lists the sites: YouTube, TikTok, X, Instagram, Reddit, Facebook, Vimeo, Twitch, SoundCloud and many more, and direct links to audio and video files. YouTube channels, playlists and posts are read as pages. Of a set or a page with several videos, the first is taken. Live streams are refused.

## The speech process

- **Parakeet** (NVIDIA, `parakeet-tdt-0.6b-v3`, int8) hears 25 European languages. **Whisper small** takes over for the others, when it is at least half sure which one it is.
- Measured on the NAS, on public recordings with a known text:

  | Recording | Wrong words | Time |
  | --- | --- | --- |
  | Voice note of 2 to 16 s | 1% | about 2 s |
  | 18 to 64 s | 3% | 5 to 12 s |
  | 10 minutes | 4% | 112 s |

  Whisper base, used before, got 8% to 41% wrong on the same recordings and took about 5 s for a voice note. A language that only Whisper knows takes about 20 s for each piece of up to 28 s.
- It starts when there is something to hear, already during the download, and ends after `MODEL_IDLE_UNLOAD_SECONDS` without work. Then its 1 to 2 GB of memory are free again.
- It hears one recording at a time and has none of the bot's keys.
- The models (1.1 GB) are downloaded into `stt/cache` on first use. Do not delete that folder.
- A recording above 30 s is played 1.5 times as fast. That costs no accuracy.

## When something is missing

| Case | What happens |
| --- | --- |
| The reply runs out of time | The words heard until then count. The text says how much of the recording that is, and the result is not kept |
| Longer than `VIDEO_MAX_DURATION` | The first part is written down and marked. YouTube has its own limit, and a longer video without captions is refused |
| A file of more than an hour | The first hour is written down and marked |
| Nobody speaks | An empty text. That is a result, not an error |
| A video without sound | `NoAudioStreamError`; the model gets a picture from the video instead |
| The process breaks down | The words so far count. Without any, the user is told, and the next recording starts a new process |

## Commands

`!watch <url>`, also `!transcribe` and `!listen`. `--force` ignores what is kept. `!video-help` explains them, and `!video-cache` shows admins the kept downloads.

## Settings

| Name | Default | Meaning |
| --- | --- | --- |
| `VIDEO_MAX_DURATION` | `600` | Seconds of a video that are written down |
| `VIDEO_MAX_DURATION_YOUTUBE` | `3600` | The same for YouTube videos without captions; `0` = no limit |
| `STT_CLIP_LONG_MEDIA` | `true` | `false` refuses longer videos instead of taking the first part |
| `STT_DIRECT_DEMUX_ENABLED` | `true` | Copy only the sound from plain video addresses |
| `YOUTUBE_TRANSCRIPT_FIRST` | `true` | Ask YouTube for captions first |
| `STT_CACHE_DIR` | `stt/cache` | Where the speech models are |
| `MODEL_IDLE_UNLOAD_SECONDS` | `900` | End the speech process after this time without work; `0` = never |
| `X_STT_TIMEOUT_S` | by length | Seconds to listen to a video from X. Without it: its length plus 45 s, at least 120 |
| `VIDEO_CACHE_DIR`, `VIDEO_CACHE_EXPIRY_DAYS` | `cache/video_audio`, `7` | Kept downloads |
| `VIDEO_MAX_CONCURRENT` | `3` | Downloads at the same time |
| `VIDEO_COOKIES_FROM_BROWSER`, `VIDEO_COOKIES_FILE`, `VIDEO_COOKIES_SITES` | none | For posts that need a login, see [CONFIGURATION.md](CONFIGURATION.md) |

Transcripts are kept for two days in `cache/stt_transcripts`.

## In the log

| Line | Meaning |
| --- | --- |
| `stt.captions language= chars= took_s=` | Captions were used |
| `stt.process_started pid=` | The speech process was started |
| `stt.heard sound_s= took_s= limit_s= chars= unclear= language= cut_short=` | A recording was written down. `language` is `-` when Parakeet heard it |
| `stt.out_of_time limit_s= heard_s= of_s=` | Time was up |
| `stt.no_sound reason=` | The file has no sound, or it cannot be read |
| `stt.process_ended code= heard_s=` | The process ended in the middle of a recording. `-9` is mostly the system, short of memory |

## Tests

```bash
uv run -m pytest tests/test_hear.py tests/test_speech_process.py tests/test_speech_listen.py tests/test_stt_speed_path.py tests/test_video_ingest.py -q
```

`test_speech_process.py` runs a true process with made-up ears. No test loads a model. After a change to what is heard or how, give `_VERSION` in `bot/hear.py` a new name, or kept transcripts hide it.
