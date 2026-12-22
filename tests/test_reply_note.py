"""Fetched content must carry a do-not-recap note and the user's own words."""

import pytest

from bot.modality import InputItem, InputModality
from bot.reply_note import REPLY_NOTE_NO_USER_TEXT, REPLY_NOTE_WITH_USER_TEXT, reply_note_for, with_reply_note
from bot.result_aggregator import ResultAggregator


def _aggregate(user_text: str, *, success: bool = True) -> str:
    aggregator = ResultAggregator()
    item = InputItem("url", "https://example.com/post", 0)
    aggregator.add_result(0, item, InputModality.GENERAL_URL, "post body", success)
    return aggregator.get_aggregated_prompt(user_text)


def test_bare_link_ends_with_no_recap_note() -> None:
    assert _aggregate("").endswith(REPLY_NOTE_NO_USER_TEXT)


def test_link_with_question_lets_user_ask_for_recap() -> None:
    prompt = _aggregate("tl;dr?")
    assert "tl;dr?" in prompt
    assert prompt.endswith(REPLY_NOTE_WITH_USER_TEXT)


def test_failed_fetch_gets_no_note() -> None:
    assert "Reply note" not in _aggregate("what is this", success=False)


def test_video_bundle_keeps_user_text() -> None:
    out = with_reply_note("transcript", "is he right?", include_user_text=True)
    assert out.index("transcript") < out.index("is he right?") < out.index(REPLY_NOTE_WITH_USER_TEXT)


def test_whitespace_user_text_counts_as_none() -> None:
    out = with_reply_note("transcript", "  ", include_user_text=True)
    assert "Original Message Text" not in out
    assert out.endswith(REPLY_NOTE_NO_USER_TEXT)


@pytest.mark.parametrize("text", ["thoughts?", "Any thoughts", "wdyt", "what do you think about this?", "what's your take", "<@123> thoughts?"])
def test_opinion_ask_gets_no_recap_note(text: str) -> None:
    assert reply_note_for(text) == REPLY_NOTE_NO_USER_TEXT


@pytest.mark.parametrize("text", ["thoughts on the rent part?", "what does he think about china", "explain this"])
def test_specific_ask_is_answered(text: str) -> None:
    assert reply_note_for(text) == REPLY_NOTE_WITH_USER_TEXT
