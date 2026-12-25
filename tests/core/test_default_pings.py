"""What a send may ping when it says nothing about it."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from bot.commands.admin_alert_manager import AdminAlertManager
from bot.core.bot import LLMBot


async def test_model_text_cannot_ping_a_server_but_an_admin_alert_can() -> None:
    bot = LLMBot(command_prefix="!", intents=discord.Intents.none(), config={})
    assert bot.allowed_mentions.to_dict() == {"parse": ["users"], "replied_user": True}

    channel = SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=1)))
    manager = AdminAlertManager.__new__(AdminAlertManager)
    manager.logger, manager.bot = MagicMock(), SimpleNamespace(get_channel=lambda _id: channel)
    session = MagicMock(content="@everyone maintenance", embed_title=None, embed_description=None, destinations=[MagicMock(channel_id=5)])
    assert (await manager.send_alert(session))["successful_sends"] == 1
    sent = bot.allowed_mentions.merge(channel.send.await_args.kwargs["allowed_mentions"])
    assert set(sent.to_dict()["parse"]) == {"everyone", "users", "roles"}
