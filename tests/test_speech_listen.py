"""What the speech process does with a sound: which model hears it, how fast, and in which pieces."""

from __future__ import annotations

import stat
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from bot.stt_pipeline import listen

RATE = 16_000
LANGUAGES = {"ar": "مرحبا", "en": "never used"}


class Parakeet:
    def __init__(self, *answers: tuple[str, float]) -> None:
        self.answers, self.heard = list(answers), []

    def recognize(self, piece, sample_rate):
        self.heard.append(len(piece))
        text, sureness = self.answers.pop(0)
        return SimpleNamespace(text=text, logprobs=[sureness] if text else [])


class Whisper:
    def __init__(self, language: str, likely: float = 0.9, compression: float = 1.2) -> None:
        self.language, self.likely, self.compression, self.heard = language, likely, compression, []

    def detect_language(self, piece):
        return self.language, self.likely, []

    def transcribe(self, piece, language, **_options):
        self.heard.append(len(piece))
        return [SimpleNamespace(text=f" {LANGUAGES[language]} ", avg_logprob=-0.3, compression_ratio=self.compression)], None


@pytest.fixture
def ears(monkeypatch):
    """Listen to *seconds* of sound with these models; every voice in *voices* is (start, end) in seconds of what Parakeet gets."""

    def hear(parakeet: Parakeet, whisper: Whisper | None = None, seconds: float = 5.0, voices=((0.5, 4.0),)):
        def ffmpeg(_ffmpeg, *arguments, sound=None):
            samples = np.frombuffer(sound, np.int16)
            assert arguments[-1] == f"atempo={listen._TEMPO}"
            return samples[: int(len(samples) / listen._TEMPO)], ""

        def load_whisper():
            assert whisper is not None, "Whisper is not needed here"
            return whisper

        found = [{"start": int(a * RATE), "end": int(b * RATE)} for a, b in voices]
        monkeypatch.setattr(listen, "_load_parakeet", lambda: parakeet)
        monkeypatch.setattr(listen, "_load_whisper", load_whisper)
        monkeypatch.setattr(listen, "_decode", lambda *_: np.ones(int(seconds * RATE), np.int16))
        monkeypatch.setattr(listen, "_ffmpeg", ffmpeg)
        monkeypatch.setattr("faster_whisper.vad.get_speech_timestamps", lambda *_: found)
        about, *pieces = listen.Listener("ffmpeg", "3600").write_down("x.ogg")
        return about, pieces

    return hear


def test_a_language_parakeet_knows_needs_no_whisper(ears) -> None:
    about, (piece,) = ears(Parakeet(("Guten Morgen.", -0.02)))
    assert about == {"seconds": 5.0, "tempo": 1.0}
    assert (piece["text"], piece["clear"], piece["language"], piece["until"]) == ("Guten Morgen.", True, "", 5.0)


def test_whisper_takes_the_languages_parakeet_does_not_know(ears) -> None:
    _, (piece,) = ears(Parakeet(("Mar haba", -0.5)), Whisper("ar"))
    assert (piece["text"], piece["clear"], piece["language"]) == ("مرحبا", True, "ar")


def test_no_words_at_all_can_be_such_a_language_too(ears) -> None:
    _, (piece,) = ears(Parakeet(("", 0.0)), Whisper("ar"))
    assert piece["text"] == "مرحبا"


@pytest.mark.parametrize(("sureness", "clear"), [(-0.2, True), (-0.6, False)])
@pytest.mark.parametrize("whisper", [Whisper("en"), Whisper("ar", likely=0.3)])
def test_badly_heard_speech_stays_with_parakeet(ears, whisper, sureness, clear) -> None:
    """A noisy recording in English, or one where nobody can tell the language."""
    _, (piece,) = ears(Parakeet(("over the noise", sureness)), whisper)
    assert (piece["text"], piece["clear"], piece["language"]) == ("over the noise", clear, "")
    assert not whisper.heard


def test_what_nobody_said_is_not_written_down(ears) -> None:
    """Noise can sound like a word. No voice was found, and Parakeet is not sure: so it was none."""
    assert ears(Parakeet(("Mm.", -0.7)), voices=())[1] == []


def test_a_word_the_voice_finder_missed_still_counts(ears) -> None:
    assert ears(Parakeet(("Yes.", -0.03)), voices=())[1][0]["text"] == "Yes."


def test_whisper_going_round_in_circles_is_left_out(ears) -> None:
    _, (piece,) = ears(Parakeet(("la", -0.9)), Whisper("ar", compression=9.0))
    assert (piece["text"], piece["clear"]) == ("", False)


def test_a_long_recording_is_played_faster_but_not_for_whisper(ears) -> None:
    parakeet, whisper = Parakeet(("First.", -0.01), ("Mar haba", -0.6)), Whisper("ar")
    about, (first, second) = ears(parakeet, whisper, seconds=60.0, voices=((0.0, 20.0), (22.0, 40.0)))

    assert about == {"seconds": 60.0, "tempo": 1.5}
    assert parakeet.heard == [20 * RATE, 18 * RATE]
    assert whisper.heard == [27 * RATE]  # the same part, as it was spoken
    assert (first["until"], second["until"]) == (30.0, 60.0)  # in the recording itself
    assert (first["text"], second["text"]) == ("First.", "مرحبا")


def test_one_language_per_recording(ears, monkeypatch) -> None:
    """Asked for each piece, the guess would flip now and then."""
    whisper = Whisper("ar")
    asked = []
    monkeypatch.setattr(whisper, "detect_language", lambda piece: asked.append(1) or ("ar", 0.9, []))
    ears(Parakeet(("a", -0.6), ("b", -0.6)), whisper, seconds=60.0, voices=((0.0, 20.0), (22.0, 40.0)))
    assert len(asked) == 1


def _voices(monkeypatch, *seconds: tuple[float, float]) -> list[np.ndarray]:
    given: list[np.ndarray] = []
    monkeypatch.setattr("faster_whisper.vad.get_speech_timestamps", lambda sound, _: given.append(sound) or [{"start": int(a * RATE), "end": int(b * RATE)} for a, b in seconds])
    return given


def test_pieces_are_cut_in_pauses_and_leave_out_long_ones(monkeypatch) -> None:
    _voices(monkeypatch, (1, 10), (11, 25), (26, 40), (100, 110))
    pieces = [(start / RATE, end / RATE) for start, end, _ in listen._pieces(np.ones(120 * RATE, np.float32))]
    assert pieces == [(1, 25), (26, 40), (100, 110)]


def test_a_short_recording_is_one_piece(monkeypatch) -> None:
    _voices(monkeypatch, (1, 2), (4, 5))
    assert listen._pieces(np.ones(6 * RATE, np.float32)) == [(0, 6 * RATE, True)]


def test_a_quiet_recording_is_turned_up_to_find_the_voice(monkeypatch) -> None:
    given = _voices(monkeypatch, (0, 1))
    listen._pieces(np.full(RATE, -50.0, np.float32))
    assert float(np.abs(given[0]).max()) == 1.0
    listen._pieces(np.zeros(RATE, np.float32))
    assert float(np.abs(given[1]).max()) == 0.0


def _ffmpeg_that(tmp_path, code: str) -> str:
    program = tmp_path / "ffmpeg"
    program.write_text(f"#!{sys.executable}\nimport sys\nsay = sys.stderr.write\nsound = sys.stdout.buffer.write\n{code}\n")
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    return str(program)


@pytest.mark.parametrize(
    ("says", "reason"),
    [
        ("", "no sound"),
        ("Stream map '0:a:0' matches no streams.", "no sound"),
        ("/secret/place/x.mp3: Invalid data found when processing input", "the file: Invalid data found when processing input"),
    ],
)
def test_why_there_is_nothing_to_listen_to(tmp_path, says, reason) -> None:
    with pytest.raises(listen.SoundError) as failure:
        listen._decode(_ffmpeg_that(tmp_path, f"say({says!r})"), "/secret/place/x.mp3", "3600")
    assert str(failure.value) == reason


def test_what_comes_before_a_damaged_spot_counts(tmp_path) -> None:
    samples = listen._decode(_ffmpeg_that(tmp_path, r"sound(b'\1\0\2\0\3'); say('Error while decoding'); sys.exit(1)"), "x.ogg", "3600")
    assert samples.tolist() == [1, 2]


def test_ffmpeg_opens_this_file_and_nothing_it_names(tmp_path) -> None:
    """A playlist sent as clip.mp4 could name an address inside the network."""
    program = _ffmpeg_that(tmp_path, f"open({str(tmp_path / 'args')!r}, 'w').write(' '.join(sys.argv[1:])); sound(b'\\1\\0')")
    listen._decode(program, "clip.mp4", "3600")
    assert "-protocol_whitelist file -i clip.mp4" in (tmp_path / "args").read_text()
