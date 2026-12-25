from __future__ import annotations

from bot import hear
from bot.stt import ModelSpec


def test_a_full_disk_does_not_lose_the_transcript(tmp_path, monkeypatch) -> None:
    """The handler named json.JSONEncodeError, which does not exist, so the save error became a crash."""

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(hear, "_transcript_cache_path", lambda key: tmp_path / f"{key}.json")
    monkeypatch.setattr(hear.json, "dump", full)
    result = hear.TranscriptResult(text="hi", segments=[], chunks=[], duration_out=1.0, model_spec=ModelSpec("tiny", "int8"), cache_hit=False, first_chunk_runtime=0.1)

    hear._store_transcript_cache("k", result)  # logs a warning, keeps going
