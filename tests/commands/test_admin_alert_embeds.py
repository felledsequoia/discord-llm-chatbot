from __future__ import annotations

from unittest.mock import Mock

import discord

from bot.commands.admin_alert_manager import AdminAlertManager


def test_oversized_alert_cards_are_cut_to_discords_limits() -> None:
    """More than 25 fields used to crash the card, and long fields were only trimmed on a copy."""
    manager = AdminAlertManager.__new__(AdminAlertManager)
    manager.logger = Mock()
    embed = discord.Embed(title="t")
    for i in range(30):
        embed.add_field(name=f"field {i}", value="v" * 2000)

    fields = manager._validate_embed_limits(embed).fields

    assert len(fields) == 25
    assert fields[-1].value == "...and 6 more fields"
    assert max(len(field.value) for field in fields) == 1024
