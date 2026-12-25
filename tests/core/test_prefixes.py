"""What can stand before a command's name."""

from types import SimpleNamespace

import pytest

from bot.core.startup import get_prefix

BOT = SimpleNamespace(user=SimpleNamespace(id=42))


@pytest.mark.parametrize(
    ("setting", "text", "prefixes"),
    [
        ("!", "!ping", ["!"]),
        ("!, ?", "?ping", ["!", "?"]),
        ("!", "<@42> !ping", ["<@42> !"]),
        ("!", "<@!42>   !ping", ["<@!42>   !"]),
        ("!", "<@7> !ping", ["!"]),  # that is somebody else
    ],
)
def test_a_mention_of_the_bot_may_stand_in_front(monkeypatch, setting: str, text: str, prefixes: list[str]) -> None:
    monkeypatch.setenv("BOT_PREFIX", setting)
    assert get_prefix(BOT, SimpleNamespace(content=text)) == prefixes


def test_before_the_bot_is_logged_in(monkeypatch) -> None:
    monkeypatch.setenv("BOT_PREFIX", "$")
    assert get_prefix(SimpleNamespace(user=None), SimpleNamespace(content="$ping")) == ["$"]
