"""What the bot takes for a command and what for talk, and who gets it: the model, the memory, the archive, a cog."""

import asyncio

import pytest

from tests.live_bot import ADMIN, AT_BOT, CHANNEL, DM, MEMBER

MODEL, MEMORY, ARCHIVE = "model", "memory", "archive"


@pytest.fixture
def got_it(live_bot, monkeypatch):
    """Type a message, then: who got it?"""
    memory, archive = [], []

    async def learn(**saved) -> None:
        memory.append(saved["text"])

    monkeypatch.setattr("bot.core.bot.enqueue_inferred_memory", learn)
    monkeypatch.setattr("bot.server_archive.ingestion_queue.ArchiveIngestionQueue.enqueue", lambda _queue, bundle: archive.append(bundle) or True)

    async def _got_it(text: str, where: int = CHANNEL) -> set[str]:
        memory.clear()
        archive.clear()
        await live_bot.type(text, by=MEMBER, where=where)
        assert live_bot.errors == []
        return {name for name, got in ((MODEL, live_bot.asked), (MEMORY, memory), (ARCHIVE, archive)) if got}

    return _got_it


@pytest.mark.parametrize(
    ("text", "where", "who"),
    [
        (f"{AT_BOT} i play the cello", CHANNEL, {MODEL, MEMORY, ARCHIVE}),
        (f"{AT_BOT} !!! i got the job", CHANNEL, {MODEL, MEMORY, ARCHIVE}),
        ("i play the cello", CHANNEL, {ARCHIVE}),
        ("i play the cello", DM, {MODEL, MEMORY}),
        ("!chat i play the cello", CHANNEL, {MODEL}),
        ("!ping", CHANNEL, set()),
        (f"{AT_BOT} !ping", CHANNEL, set()),
        (f"{AT_BOT} !Remindme", CHANNEL, set()),
        ("!memory add i play the cello", CHANNEL, set()),
        ("!memory add i play the cello", DM, set()),
        ("!play a song", CHANNEL, {ARCHIVE}),  # for another bot
    ],
)
async def test_who_gets_a_message(got_it, text: str, where: int, who: set[str]) -> None:
    assert await got_it(text, where) == who


@pytest.mark.parametrize(("text", "who"), [("!play a song", {MODEL, ARCHIVE}), ("!!! wow", {ARCHIVE}), ("hello", {ARCHIVE})])
async def test_a_prefix_is_enough_where_no_mention_is_required(live_bot, got_it, monkeypatch, text: str, who: set[str]) -> None:
    monkeypatch.setitem(live_bot.bot.router.config, "REQUIRE_MENTION_IN_GUILDS", False)
    assert await got_it(text) == who


async def test_a_command_is_not_told_to_the_model_later(live_bot) -> None:
    await live_bot.type("!memory add i play the cello", where=DM)
    await live_bot.type("!memory clear", where=DM, then="yes")
    await live_bot.type("what do i play?", where=DM)
    assert live_bot.asked
    assert "cello" not in str(live_bot.asked)


async def test_a_slow_command_does_not_hold_up_the_next_message(live_bot, monkeypatch) -> None:
    async def scan(_cog, ctx, *_args) -> None:
        await ctx.send("scanning")
        while "Pong!" not in str(live_bot.sent):
            await asyncio.sleep(0.01)
        await ctx.send("scanned")

    monkeypatch.setattr(live_bot.bot.get_command("rag scan"), "_callback", scan)
    await live_bot.type("!rag scan", then="!ping")
    assert [line.split("!")[0] for line in live_bot.sent] == ["scanning", "Pong", "scanned"]


async def test_the_bot_can_stop_while_a_command_waits_for_an_answer(live_bot) -> None:
    """discord.py keeps the cancel of a running command to itself, so the worker went on to the next message."""
    live_bot._deliver("!memory clear", ADMIN, CHANNEL)
    while not live_bot.sent:
        await asyncio.sleep(0.01)
    await asyncio.wait_for(live_bot.bot.message_processor.shutdown(), timeout=2)
