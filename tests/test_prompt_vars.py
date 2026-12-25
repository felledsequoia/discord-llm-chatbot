"""Tests for request-time prompt placeholders [IV]."""

from datetime import UTC, datetime

from bot.config.prompts import home_now, render_prompt_vars

_NOW = datetime(2026, 10, 19, 1, 30, tzinfo=UTC)


def test_fills_date_and_time():
    text = "* it's {current_date}, {current_time_utc} utc right now."
    assert render_prompt_vars(text, _NOW) == "* it's monday 2026-10-19, 01:30 utc right now."


def test_fills_the_clock_of_a_place():
    """In the evening the UTC date is already tomorrow's."""
    text = "it's {current_date:America/New_York}, {current_time:America/New_York} in new york."
    assert render_prompt_vars(text, _NOW) == "it's sunday 2026-10-18, 9:30 pm in new york."
    assert home_now(text, _NOW).strftime("%A %H:%M") == "Sunday 21:30"


def test_misspelled_place_falls_back_to_utc():
    for zone in ("America/New_Yrok", "America"):
        text = f"{{current_date:{zone}}} {{current_time:{zone}}}"
        assert render_prompt_vars(text, _NOW) == "monday 2026-10-19 1:30 am"
        assert home_now(text, _NOW) == _NOW


def test_prompt_without_a_place_is_on_utc():
    for text in (None, "", "plain", "{current_date}"):
        assert home_now(text, _NOW).strftime("%A %H:%M") == "Monday 01:30"


def test_leaves_other_braces_alone():
    text = "use {name} and {current_date}"
    assert render_prompt_vars(text, _NOW) == "use {name} and monday 2026-10-19"


def test_no_placeholder_is_identity():
    text = "plain prompt {x}"
    assert render_prompt_vars(text, _NOW) is text
