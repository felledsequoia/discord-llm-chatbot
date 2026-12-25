"""Which places of a server the archive reads."""

from types import SimpleNamespace

from bot.server_archive.sync import _guild_sync_targets


def test_every_place_with_messages_once() -> None:
    chat, voice, thread = (SimpleNamespace(id=number, history=None) for number in (1, 2, 3))
    category = SimpleNamespace(id=4)  # holds channels, but no messages
    guild = SimpleNamespace(text_channels=[chat], channels=[category, chat, voice], threads=[thread])
    assert _guild_sync_targets(guild) == [chat, voice, thread]
