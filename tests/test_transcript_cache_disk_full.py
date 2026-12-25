from __future__ import annotations

from types import SimpleNamespace

from bot import hear


def test_a_full_disk_does_not_lose_the_transcript(tmp_path, monkeypatch) -> None:
    """The handler named json.JSONEncodeError, which does not exist, so the save error became a crash."""

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(hear, "_transcript_cache_path", lambda key: tmp_path / f"{key}.json")
    monkeypatch.setattr(hear.json, "dump", full)
    result = SimpleNamespace(text="hi", segments=[], chunks=[], duration_out=1.0, first_chunk_runtime=0.1, model_spec=SimpleNamespace(size="tiny", compute_type="int8"))

    hear._store_transcript_cache("k", result)  # logs a warning, keeps going
