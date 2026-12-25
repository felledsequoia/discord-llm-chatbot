"""LOW_RESOURCE_MODE picks the smaller defaults."""

import pytest

from bot.config import _base


@pytest.mark.parametrize(("low", "messages"), [(False, 5000), (True, 64)])
def test_how_many_messages_the_bot_remembers(monkeypatch, low, messages) -> None:
    monkeypatch.delenv("DISCORD_MESSAGE_CACHE_MAX", raising=False)
    monkeypatch.setattr(_base, "_low_resource_mode_env", low)
    assert _base._build_config(lambda _name, default=None: default)["DISCORD_MESSAGE_CACHE_MAX"] == messages
