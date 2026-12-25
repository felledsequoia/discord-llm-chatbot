"""What Whisper hears, one window of sound at a time. [REH]"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from bot import hear
from bot.exceptions import InferenceError
from bot.stt import ModelSpec

RATE, WINDOW, OVERLAP = 1000, 1000, 250


def _said(text: str, loops: bool = False) -> list[SimpleNamespace]:
    return [SimpleNamespace(start=0.0, end=0.7, text=text, avg_logprob=-0.3, no_speech_prob=0.02, compression_ratio=8.0 if loops else 1.4)]


def _guess(*languages: tuple[str, float]) -> SimpleNamespace:
    return SimpleNamespace(language=languages[0][0], language_probability=languages[0][1], all_language_probs=list(languages))


ENGLISH = _guess(("en", 0.99), ("cy", 0.001))


class _Model:
    """Answers each window through ``answer(window number, language asked for)``."""

    def __init__(self, answer) -> None:
        self.answer, self.windows, self.languages = answer, [], []

    def transcribe(self, window, *, language, **_options):
        self.windows.append(np.rint(window * 32768).astype(int))
        self.languages.append(language)
        segments, info = self.answer(len(self.windows) - 1, language)
        return iter(segments), info


class _Stream:
    """Sound in which every sample holds its own number, so order and gaps show."""

    def __init__(self, samples: int) -> None:
        self.sound, self.duration_out, self.aborted = np.arange(samples, dtype="<i2"), samples / RATE, False

    async def iter_frames(self):
        for start in range(0, len(self.sound), 160):
            yield self.sound[start : start + 160].tobytes()

    async def abort(self) -> None:
        self.aborted = True


@pytest.fixture
def listen(monkeypatch, tmp_path):
    """listen(answer, samples) -> the transcript and the model that was asked."""
    monkeypatch.setattr(hear, "CHUNK_WINDOW_S", WINDOW / RATE)
    monkeypatch.setattr(hear, "CHUNK_OVERLAP_S", OVERLAP / RATE)
    monkeypatch.setattr(hear, "_transcript_cache_path", lambda key: tmp_path / f"{key}.json")

    async def _listen(answer, samples: int, language: str | None = None):
        model = _Model(answer)
        pre = SimpleNamespace(stream=_Stream(samples), sample_rate=RATE, duration_in=samples / RATE, duration_out=0.0, atempo_applied=False, cache_key="clip")
        result = await hear._transcribe_with_model(model, ModelSpec("base", "int8"), pre, hear.SpanRecorder(), SimpleNamespace(check=lambda _stage: None), language=language)
        return result, model

    return _listen


async def test_every_window_goes_on_where_the_last_one_ended(listen) -> None:
    """The overlap was put behind the sound that already waited, so each seam was out of order."""
    result, model = await listen(lambda n, _: (_said(f"part {n}"), ENGLISH), 2600)
    assert [int(w[0]) for w in model.windows] == [0, 750, 1500, 2250]
    assert all((np.diff(w) == 1).all() for w in model.windows)
    assert model.windows[-1][-1] == 2599
    assert result.text == "part 0 part 1 part 2 part 3"


async def test_a_quiet_start_does_not_hide_the_words_after_it(listen) -> None:
    """A first window without words ended the job, and its guess at a language stuck."""
    french = _guess(("fr", 0.9), ("en", 0.05))
    result, model = await listen(lambda n, _: ([], _guess(("cy", 0.3), ("en", 0.2))) if n == 0 else (_said(f"mot {n}"), french), 2600)
    assert result.text == "mot 1 mot 2 mot 3"
    assert model.languages == [None, None, "fr", "fr"]
    assert result.language_detected == "fr"


async def test_nobody_speaking_is_a_result_and_not_a_failure(listen) -> None:
    result, _ = await listen(lambda *_: ([], _guess(("en", 0.2), ("cy", 0.1))), 2600)
    assert (result.text, result.aborted, result.language_detected) == ("", False, None)


async def test_a_wrong_first_guess_gives_way_to_the_runner_up(listen) -> None:
    """A British speaker came out as one Welsh phrase over and over (live, 2026-12-17)."""
    welsh = _guess(("cy", 0.557), ("en", 0.41))
    result, model = await listen(lambda n, language: (_said("gwaith " * 20, loops=True), welsh) if language is None else (_said(f"words {n}"), ENGLISH), 1500)
    assert model.languages == [None, "en", "en"]
    assert result.text == "words 1 words 2"
    assert (result.language_detected, result.language_confidence) == ("en", 0.41)


@pytest.mark.parametrize(("runner_up", "asked"), [(("en", 0.41), [None, "en"]), (("en", 0.02), [None])])
async def test_a_loop_the_runner_up_cannot_fix_keeps_the_first_guess(listen, runner_up, asked) -> None:
    result, model = await listen(lambda *_: (_said("la la la", loops=True), _guess(("cy", 0.557), runner_up)), 900)
    assert model.languages == asked
    assert (result.text, result.language_detected) == ("la la la", "cy")


async def test_a_given_language_is_never_second_guessed(listen) -> None:
    _, model = await listen(lambda *_: (_said("la la la", loops=True), _guess(("cy", 1.0))), 1500, language="cy")
    assert model.languages == ["cy", "cy"]


@pytest.mark.parametrize(("new_samples", "windows"), [(0, 1), (50, 1), (150, 2)])
async def test_a_last_window_needs_new_sound(listen, new_samples, windows) -> None:
    _, model = await listen(lambda n, _: (_said(f"part {n}"), ENGLISH), WINDOW + new_samples)
    assert len(model.windows) == windows


async def test_sureness_and_language_reach_the_caller_and_the_cache(listen) -> None:
    """The scores were worked out and dropped, so the guard against made-up lines never ran."""
    fresh, _ = await listen(lambda n, _: (_said(f"part {n}"), ENGLISH), 2600)
    kept, model = await listen(lambda *_: pytest.fail("the cache was not used"), 2600)
    assert kept.cache_hit and not model.windows
    for result in (fresh, kept):
        assert (result.confidence_status, result.language_detected, result.language_confidence) == ("high", "en", 0.99)
        assert result.confidence > 0.8


@pytest.mark.parametrize(("slow_window", "text", "why"), [(0, "part 0", "time_budget"), (3, "part 0 part 1 part 2 part 3", None)])
async def test_only_sound_left_over_makes_a_transcript_partial(listen, monkeypatch, slow_window, text, why) -> None:
    now = [0.0]
    monkeypatch.setattr(hear.time, "perf_counter", lambda: now[0])

    def _answer(n: int, _language):
        now[0] += 1000 if n == slow_window else 0
        return _said(f"part {n}"), ENGLISH

    result, _ = await listen(_answer, 2600)
    assert (result.text, result.aborted, result.abort_reason) == (text, why is not None, why)


async def test_cut_off_before_any_word_is_a_failure(monkeypatch, tmp_path) -> None:
    """Nobody knows whether somebody speaks in it, so "no speech" would be a guess."""
    cut = hear.TranscriptResult(text="", segments=[], chunks=[], duration_out=0.0, model_spec=ModelSpec("base", "int8"), cache_hit=False, first_chunk_runtime=0.0, aborted=True, abort_reason="time_budget")

    async def _run_whisper(*_args, **_kwargs):
        return cut

    monkeypatch.setattr(hear, "_run_whisper", _run_whisper)
    pre = SimpleNamespace(source_path=tmp_path / "clip.m4a", duration_in=60.0)
    with pytest.raises(InferenceError):
        await hear._run_whisper_with_fallback(pre, hear.SpanRecorder(), ModelSpec("base", "int8"), SimpleNamespace(check=lambda _stage: None))
