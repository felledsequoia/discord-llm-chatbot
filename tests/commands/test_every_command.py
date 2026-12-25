"""Type every command into the real bot, and read what it answers. [CA]"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from discord.ext import commands

from bot.action import BotAction
from tests.live_bot import ADMIN, AT_BOT, CHANNEL, DM, MEMBER, MODEL_ANSWER, OTHER_ADMIN, SERVER

# What to type, and words that have to be in the answer. In this order: a memory has to be added before it is listed.
ANSWERS = {
    "!ping": "Pong!",
    "!PING": "Pong!",
    "!help": "Bot Capability Card",
    "!status": "Bot Status",
    "!feature": "Usage: `!feature",
    "!img": "`!img <description>`",
    "!Img": "`!img <description>`",
    "!search": "`!search <query>`",
    "!news": "GUARDIAN_API_KEY",
    "!ss": "`!ss <url>`",
    "!ss https://example.com": "a page about pandas",
    "!watch": "`!watch <url>`",
    "!video-help": "`!watch <url>`",
    "!video-cache": "Video cache",
    "!tts": "'on', 'off'",
    "!tts on": "enabled for you",
    "!tts off": "disabled for you",
    "!tts all": "`!tts all <setting>`",
    "!say": "provide text to speak",
    "!speak": "next response will be spoken",
    "!memory": "`!memory add <content>`",
    "!memory add I like red pandas a lot": "Memory saved",
    "!memory list": "red pandas",
    "!memory-add": "`!memory-add <content>`",
    "!memory-add I like green tea a lot": "Memory saved",
    "!memory-show": "green tea",
    "!memory-search": "`!memory-search <query>`",
    "!memory-search pandas": "red pandas",
    "!memory-del green tea": "Deleted memory",
    "!memory-review": "red pandas",
    "!memories-show": "red pandas",
    "!memory-export": "red pandas",
    "!memory-forget": "`!memory-forget <memory_id>`",
    "!memory-status": "Memory Service Status",
    "!memory-disable": "Memory is off for you",
    "!memory-enable": "re-enabled",
    "!memory-wipe": "Wiped 1 ",
    "!memory clear": "Wiped 0 ",
    "!memory-distill-status": "Memory Distiller Status",
    "!memory-distill-once": "Memory Distillation Started",
    "!memory-distill-dryrun": "`!memory-distill-dryrun <mode>`",
    "!server-memory": "`!server-memory add <content>`",
    "!server-memory add we meet on fridays": "Server memory added",
    "!server-memory list": "we meet on fridays",
    "!server-memory clear": "cleared 1 ",
    "!context_stats": "This chat",
    "!context_help": "`!context_stats`",
    "!context_reset": "forgot this chat",
    "!privacy_optout": "deleted your messages",
    "!privacy_optin": "I store your messages",
    "!reload-config": "Previous config kept active",
    "!config-status": "Configuration Status",
    "!config-help": "!reload-config",
    "!clean": "Cleanup",
    "!clean-status": "Janitor Status",
    "!clean-help": "!clean",
    "!rag": "`!rag search <query>`",
    "!rag status": "RAG System Status",
    "!rag search": "`!rag search <query>`",
    "!rag scan": "`ENABLE_RAG`",
    "!rag wipe": "`ENABLE_RAG`",
    "!index": "`!index <text>`",
    "!remindme": "when should I remind you",
    "!remindme in 2 hours to drink water": "drink water",
    "!reminders": "drink water",
    "!reminders cancel": "`!reminders cancel <id>`",
    "!unremind": "`!reminders cancel <id>`",
    "!timezone london": "Europe/London",
    "!archive-status": "Server Archive Status",
    "!archive-search": "`!archive-search <query>`",
    "!archive-sync": "sync started",
    "!archive-sync-channel": "sync started",
    "!archive-pause": "paused",
    "!archive-resume": "resumed",
    "!alert": "lert system",  # is off, or not for this person
}
PLACES = {"server": ("{}", ADMIN, CHANNEL), "with @bot": (AT_BOT + " {}", OTHER_ADMIN, CHANNEL), "DM": ("{}", ADMIN, DM)}


def _command(bot: commands.Bot, text: str) -> commands.Command | None:
    words = text.removeprefix("!").split()
    return bot.get_command(" ".join(words[:2])) or bot.get_command(words[0])


@pytest.fixture
def page(monkeypatch) -> None:
    """What `!ss` finds."""
    monkeypatch.setattr("bot.utils.external_api.external_screenshot", AsyncMock(return_value="page.png"))
    monkeypatch.setattr("bot.routing.screenshot_handler.see_infer", AsyncMock(return_value=BotAction(content="a page about pandas")))


@pytest.mark.parametrize("place", PLACES)
async def test_every_command_answers(live_bot, page, place: str) -> None:
    form, by, where = PLACES[place]
    wrong = {}
    for text, words in ANSWERS.items():
        command = _command(live_bot.bot, text)
        if where == DM and command and (command.checks or command.root_parent and command.root_parent.checks):
            continue  # only for the admins of a server
        answer = await live_bot.type(form.format(text), by=by, where=where, then="yes" if text.endswith("clear") else None)
        if words not in answer or live_bot.asked or live_bot.errors:
            wrong[text] = (answer[:200], "asked the model" if live_bot.asked else "", live_bot.errors[:1])
    assert wrong == {}


async def test_no_command_is_left_out(live_bot) -> None:
    typed = {command.qualified_name for text in ANSWERS if (command := _command(live_bot.bot, text))}
    assert {command.qualified_name for command in live_bot.bot.walk_commands()} - typed == set()


@pytest.mark.parametrize(("text", "words"), [("!archive-status", "only works in a server"), ("!tts all on", "only works in a server"), ("!status", "Administrator")])
async def test_a_refusal_says_why(live_bot, text: str, words: str) -> None:
    assert words in await live_bot.type(text, where=DM)
    assert live_bot.errors == []  # it is not the bot that made a mistake


async def test_a_switched_off_feature_is_off_at_once(live_bot) -> None:
    picture = {"id": "1", "filename": "cat.png", "size": 10, "url": "https://cdn.test/cat.png", "proxy_url": "https://cdn.test/cat.png", "content_type": "image/png"}
    typed = {
        "vision": (f"{AT_BOT} what is this", {"attachments": [picture]}, "Vision is disabled"),
        "images": ("!img a cat", {}, "Image generation is disabled"),
        "web": (f"{AT_BOT} what does https://example.com say", {}, "Web extraction is disabled"),
    }
    for feature, (text, extra, words) in typed.items():
        assert "now disabled" in await live_bot.type(f"!feature {feature} off")
        assert words in await live_bot.type(text, by=MEMBER, **extra)
        assert (live_bot.asked, live_bot.errors) == ([], [])


async def test_the_knowledge_base_is_emptied_only_after_a_yes(live_bot, monkeypatch) -> None:
    engine = SimpleNamespace(wipe_collection=AsyncMock(return_value=True))
    monkeypatch.setattr(live_bot.bot.get_cog("RAGCommands"), "_engine", AsyncMock(return_value=engine))
    with monkeypatch.context() as impatient:
        impatient.setattr("bot.core.confirm.CONFIRM_WAIT_S", 0.05)
        assert "Cancelled" in await live_bot.type("!rag wipe")
    engine.wipe_collection.assert_not_awaited()
    assert "is empty now" in await live_bot.type("!rag wipe", then="yes")


async def test_server_memories_are_kept_and_used(live_bot, tmp_path) -> None:
    def on_disk() -> list[str]:
        return [memory["content"] for memory in json.loads((tmp_path / "server_profiles" / f"{SERVER}.json").read_text())["memories"]]

    async def told_to_the_model(where: int) -> bool:
        assert MODEL_ANSWER in await live_bot.type(f"{AT_BOT} when do we meet?", by=MEMBER, where=where)
        return "we meet on fridays" in json.dumps(live_bot.asked)

    await live_bot.type("!server-memory add we meet on fridays")
    assert on_disk() == ["we meet on fridays"]
    assert await told_to_the_model(CHANNEL)
    assert not await told_to_the_model(DM)

    await live_bot.type("!server-memory clear", then="yes")
    assert on_disk() == []
    assert not await told_to_the_model(CHANNEL)
