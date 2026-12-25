"""What the picture model wrote reaches the text model whole. [REH]"""

from __future__ import annotations

import pytest

from bot.router import Router


@pytest.fixture
def notes():
    """What the text model gets to read of the picture model's words."""
    router = Router.__new__(Router)
    router.config = {"VL_NOTES_MAX_CHARS": 1600}
    return router._sanitize_perception_notes


def test_tweet_image_notes_use_notes_budget_not_reply_cap(notes):
    raw = "\n".join(f"line {i}: " + "word " * 15 for i in range(12)).strip()  # ~1000 chars, 12 lines
    assert notes(raw) == raw


def test_a_numbered_list_in_a_picture_reaches_the_text_model(notes):
    raw = "a quiz with three questions:\n1. what is 2 + 2?\n2) name a river\nsteps: read the rules first\n- rules: no phones"
    assert notes(raw) == raw


def test_thinking_of_the_picture_model_is_not_part_of_its_notes(notes):
    assert notes("<think>they want the headline</think>\nthe headline says: shop closes on friday") == "the headline says: shop closes on friday"


def test_long_notes_end_at_a_sentence(notes):
    out = notes("a sentence about the picture. " * 100)
    assert 1500 < len(out) <= 1601
    assert out.endswith("picture.…")
