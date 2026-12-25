"""The archive follows what happens to a message on Discord after it was stored."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import discord
import pytest

import bot.server_archive.service as service_module
import bot.server_archive.sync as sync_module
from bot.core.bot import LLMBot
from bot.core.message_processor import MessageProcessor
from bot.server_archive.models import ArchiveSyncState
from bot.server_archive.service import ServerArchiveService
from tests.live_bot import CHANNEL as CHANNEL_ID
from tests.live_bot import MEMBER, SERVER
from tests.live_bot import _message as _raw_message
from tests.waiting import until

GUILD = SimpleNamespace(id=1, name="Guild", me=None)
CHANNEL = SimpleNamespace(id=11, name="general", guild=GUILD)


def _message(number: int, text: str, *, edited: bool = False, by_bot: bool = False, author_id: int = 21) -> SimpleNamespace:
    now = discord.utils.snowflake_time(number)
    author = SimpleNamespace(id=author_id, bot=by_bot, display_name="Alice", name="alice")
    return SimpleNamespace(
        id=number,
        guild=GUILD,
        channel=CHANNEL,
        author=author,
        content=text,
        clean_content=text,
        attachments=[],
        mentions=[],
        embeds=[],
        created_at=now,
        edited_at=now if edited else None,
        jump_url=None,
        reference=None,
    )


@pytest.fixture
async def start(tmp_path, monkeypatch):
    """Start an archive service on the same file; every one is stopped at the end."""
    started = []
    monkeypatch.setattr(sync_module, "PAGE_PAUSE_S", 0)

    async def _start(**settings) -> ServerArchiveService:
        config = {"SERVER_ARCHIVE_ENABLED": True, "SERVER_ARCHIVE_DB_PATH": str(tmp_path / "a.sqlite3"), "SERVER_ARCHIVE_SYNC_ON_START": False, **settings}
        monkeypatch.setattr(service_module, "load_config", lambda: config)
        service = ServerArchiveService(SimpleNamespace(command_prefix="!", all_commands={"memory-add": object()}))
        await service.start()
        started.append(service)
        return service

    yield _start
    for service in started:
        await service.stop()


async def _archive_of(live_bot) -> ServerArchiveService:
    await until(lambda: live_bot.bot.archive_service, within_s=10)
    return live_bot.bot.archive_service


async def _found(service: ServerArchiveService, words: str, **how) -> list[str]:
    await service.queue.drain()
    return [result.message_id for result in await service.search(words, guild_id="1", **how)]


async def test_an_edit_replaces_the_stored_text(start) -> None:
    service = await start()
    bot = SimpleNamespace(archive_service=service)
    await service.enqueue_live_message(_message(100, "my number is 555"))
    await LLMBot.on_raw_message_edit(bot, SimpleNamespace(message_id=100, message=_message(100, "never mind", edited=True)))
    assert await _found(service, "555") == []
    assert await _found(service, "mind") == ["100"]


async def test_a_link_preview_arriving_late_is_not_an_edit(start) -> None:
    service = await start()
    await service.on_message_edit(SimpleNamespace(message=_message(100, "look https://example.com")))
    assert service.queue.stats.enqueued == 0


async def test_private_messages_never_go_in(start) -> None:
    service = await start()
    private = _message(100, "just between us", edited=True)
    private.guild = None
    assert not await service.enqueue_live_message(private)
    await service.on_message_edit(SimpleNamespace(message=private))
    assert service.queue.stats.enqueued == 0


async def test_deleted_messages_cannot_be_looked_up(start) -> None:
    service = await start()
    bot = SimpleNamespace(archive_service=service)
    for number in (100, 101, 102, 103):
        await service.enqueue_live_message(_message(number, "my address"))
    await LLMBot.on_raw_message_delete(bot, SimpleNamespace(message_id=100))  # at once: may still wait to be written
    await LLMBot.on_raw_bulk_message_delete(bot, SimpleNamespace(message_ids={101, 102}))
    assert await _found(service, "address") == ["103"]
    assert await service.get_message_by_id("100") is None


async def test_a_message_deleted_at_once_is_never_stored(start) -> None:
    """The archive gets its copy in a task of its own, which can come after the delete of a moderation bot."""
    service = await start()
    await service.forget([100])
    assert not await service.enqueue_live_message(_message(100, "spam"))


async def test_a_delete_counts_while_the_archive_is_paused(start) -> None:
    service = await start()
    await service.enqueue_live_message(_message(100, "my address"))
    service.pause()
    await service.forget([100])
    assert await _found(service, "address") == []


async def test_events_before_the_archive_is_up_are_ignored() -> None:
    bot = SimpleNamespace(archive_service=None)
    await LLMBot.on_raw_message_delete(bot, SimpleNamespace(message_id=1))
    await LLMBot.on_raw_bulk_message_delete(bot, SimpleNamespace(message_ids={1}))
    await LLMBot.on_raw_message_edit(bot, SimpleNamespace(message_id=1, message=_message(1, "x", edited=True)))


@pytest.mark.parametrize("author_id", [99, 50], ids=["this bot", "another bot"])
@pytest.mark.parametrize("wanted", [True, False])
async def test_the_setting_decides_about_bots_messages(start, wanted, author_id) -> None:
    service = await start(SERVER_ARCHIVE_ARCHIVE_BOT_MESSAGES=wanted)
    processor = MessageProcessor(SimpleNamespace(archive_service=service, user=SimpleNamespace(id=99), config={}))
    assert not await processor.on_message(_message(100, "the answer", by_bot=True, author_id=author_id))  # not to be answered
    await asyncio.sleep(0)  # the archive gets its copy in a task of its own
    assert await _found(service, "answer") == (["100"] if wanted else [])


class _Channel(SimpleNamespace):
    def __init__(self, **kwargs) -> None:
        super().__init__(read=[], **kwargs)

    def history(self, *, after, **_kwargs):
        async def messages():
            for message in self.messages:
                if after is None or message.id > after.id:
                    self.read.append(message.id)
                    yield message

        return messages()

    def permissions_for(self, _member) -> discord.Permissions:
        return discord.Permissions(read_message_history=True)


def _at(minute: int) -> int:
    """The id of a message sent then."""
    return discord.utils.time_snowflake(datetime(2026, 1, 1, 12, minute, tzinfo=UTC))


async def test_a_sync_keeps_what_live_messages_keep(start) -> None:
    """A sync used its own rules: commands went in, and the setting for bots was ignored."""
    service = await start(SERVER_ARCHIVE_ARCHIVE_BOT_MESSAGES=True)
    old = [_message(1, "hello there"), _message(2, "!memory-add my address"), _message(3, "hello human", by_bot=True)]
    assert await service.sync_channel(_Channel(id=11, guild=GUILD, messages=old)) == 2
    assert await _found(service, "address") == []
    assert sorted(await _found(service, "hello")) == ["1", "3"]


async def test_a_sync_hides_what_is_gone_on_discord(start, monkeypatch) -> None:
    """Deleted or changed while the bot was offline."""
    monkeypatch.setattr(sync_module, "PAGE_SIZE", 2)
    service = await start()
    for minute, text in enumerate(("hello one", "hello two", "hello three", "hello four", "hello newest")):
        await service.enqueue_live_message(_message(_at(minute), text))
    arrived_meanwhile = discord.utils.time_snowflake(discord.utils.utcnow())
    await service.enqueue_live_message(_message(arrived_meanwhile, "hello latest"))
    elsewhere = _message(_at(1) + 1, "hello elsewhere")
    elsewhere.channel = SimpleNamespace(id=12, name="other", guild=GUILD)
    await service.enqueue_live_message(elsewhere)
    await service.queue.drain()

    there = [_message(_at(0), "hello one"), _message(_at(2), "goodbye three", edited=True), _message(_at(3), "hello four")]
    await service.sync_channel(_Channel(id=11, guild=GUILD, messages=there))
    assert set(await _found(service, "hello")) == {str(_at(0)), str(_at(3)), str(arrived_meanwhile), str(elsewhere.id)}
    assert await _found(service, "goodbye") == [str(_at(2))]


async def test_a_message_deleted_while_its_page_is_read_stays_out(start) -> None:
    """The page was asked for before and still has the message. Writing it brought the message back."""
    service = await start()

    class DeletedMeanwhile(_Channel):
        async def history(self, **_kwargs):
            for message in self.messages:
                yield message
            await service.forget([self.messages[0].id])

    messages = [_message(_at(minute), "hello") for minute in range(2)]
    await service.sync_channel(DeletedMeanwhile(id=11, guild=GUILD, messages=messages))
    assert await _found(service, "hello") == [str(_at(1))]


async def test_a_channel_that_was_emptied_is_empty_here_too(start) -> None:
    service = await start()
    await service.enqueue_live_message(_message(_at(0), "hello"))
    await service.queue.drain()
    await service.sync_channel(_Channel(id=11, guild=GUILD, messages=[]))
    assert await _found(service, "hello") == []


@pytest.mark.parametrize("at_first", [False, True], ids=["from the start", "during the copy"])
async def test_a_channel_the_bot_may_no_longer_read_is_not_emptied(start, at_first) -> None:
    """Without the right to read the history Discord answers with no messages instead of refusing."""
    service = await start()
    await service.enqueue_live_message(_message(_at(0), "hello"))
    await service.queue.drain()
    rights = iter([at_first])
    channel = _Channel(id=11, guild=GUILD, messages=[], permissions_for=lambda _member: discord.Permissions(read_message_history=next(rights, False)))
    await service.sync_channel(channel)
    assert await _found(service, "hello") == [str(_at(0))]
    assert (await service.store.get_sync_state(guild_id="1", channel_id="11")).status == "permission_error"


async def test_a_closed_channel_is_not_asked_for_messages(start) -> None:
    """At every start Discord was asked for 23 channels that it refuses."""
    service = await start()
    channel = _Channel(id=11, guild=GUILD, messages=[_message(_at(0), "hello")], permissions_for=lambda _member: discord.Permissions.none())
    assert (await service.sync_channel(channel), channel.read) == (0, [])


async def test_a_copy_leaves_room_for_replies(start, monkeypatch) -> None:
    """Discord counts the copy of a channel and the replies in it together. The context of a reply came late or not at all."""
    service = await start()
    monkeypatch.setattr(sync_module, "PAGE_SIZE", 2)
    monkeypatch.setattr(sync_module, "PAGE_PAUSE_S", 60)
    channel = _Channel(id=11, guild=GUILD, messages=[_message(_at(0), "hello")])
    assert await asyncio.wait_for(service.sync_channel(channel), 10) == 1  # a short page is the last: nothing to wait for

    channel = _Channel(id=12, guild=GUILD, messages=[_message(_at(minute), "hello") for minute in range(3)])
    sync = asyncio.create_task(service.sync_channel(channel))
    await until(lambda: len(channel.read) == 2, within_s=10)
    await asyncio.wait({sync}, timeout=0.2)  # time enough for a copy that does not wait
    sync.cancel()
    await asyncio.wait({sync})
    assert len(channel.read) == 2


async def test_the_next_sync_only_looks_at_what_came_since(start) -> None:
    service = await start()
    for minute in range(4):
        await service.enqueue_live_message(_message(_at(minute), "hello"))
    await service.queue.drain()
    state = ArchiveSyncState(scope_key="1:11:", guild_id="1", channel_id="11", last_message_id=str(_at(1)), status="complete")
    await service.store.set_sync_state(state)

    assert await service.sync_channel(_Channel(id=11, guild=GUILD, messages=[_message(_at(3), "hello")])) == 1
    assert set(await _found(service, "hello")) == {str(_at(0)), str(_at(1)), str(_at(3))}  # the third was deleted


async def test_a_channel_full_of_skipped_messages_is_read_once(start) -> None:
    """The place to continue from was only kept for stored messages: a channel of bot posts was read in full at every start."""
    service = await start()
    channel = _Channel(id=11, guild=GUILD, messages=[_message(_at(minute), "feed", by_bot=True) for minute in range(3)])
    assert await service.sync_channel(channel) == 0
    assert (await service.store.get_sync_state(guild_id="1", channel_id="11")).last_message_id == str(_at(2))


@pytest.mark.parametrize("whole_server", [True, False])
async def test_pausing_holds_a_running_sync(start, monkeypatch, whole_server) -> None:
    """``!archive-pause`` answers "full sync paused", but only syncs started later took notice."""
    monkeypatch.setattr(sync_module, "PAGE_SIZE", 1)
    service = await start()
    read = []

    class PausedAtTheFirst(_Channel):
        def history(self, **_kwargs):
            async def messages():
                for message in self.messages:
                    if not read:
                        service.pause()
                    read.append(message.id)
                    yield message

            return messages()

    channel = PausedAtTheFirst(id=11, guild=GUILD, messages=[_message(_at(minute), "hello") for minute in range(3)])
    sync = asyncio.create_task(service.sync_guild(SimpleNamespace(id=1, channels=[channel])) if whole_server else service.sync_channel(channel))
    await until(lambda: read, within_s=10)
    await asyncio.wait({sync}, timeout=0.2)  # time enough for a sync that does not stop
    assert len(read) == 1
    service.resume()
    assert await sync == 3


async def test_two_channels_are_copied_at_once(start) -> None:
    both_started = asyncio.Barrier(2)

    class Meeting(_Channel):
        def history(self, **kwargs):
            async def messages():
                await asyncio.wait_for(both_started.wait(), 5)
                yield self.messages[0]

            return messages()

    service = await start()
    channels = [Meeting(id=number, guild=GUILD, messages=[_message(_at(number), "hello")]) for number in (11, 12)]
    assert await service.sync_guild(SimpleNamespace(id=1, channels=channels)) == 2


async def test_every_connection_brings_what_was_missed(live_bot) -> None:
    """The setting was on, but the copy ran before the login, when the bot knows no server. It never copied anything."""
    archive = await _archive_of(live_bot)
    for text in ("written before the bot came", "written while it was away"):
        live_bot.history.insert(0, _raw_message(MEMBER, text, CHANNEL_ID))
        await live_bot.bot.on_ready()
        await archive._sync_start_task
        assert [result.content for result in await archive.search(text, guild_id=str(SERVER))] == [text]


async def test_no_copy_without_the_setting(live_bot) -> None:
    archive = await _archive_of(live_bot)
    archive.sync_on_start = False
    await live_bot.bot.on_ready()
    assert archive._sync_start_task is None


async def test_a_sync_cut_off_by_a_restart_can_run_again(start) -> None:
    service = await start()
    for scope, channel_id in (("1::", None), ("1:11:", "11")):
        await service.store.set_sync_state(ArchiveSyncState(scope_key=scope, guild_id="1", channel_id=channel_id, status="running"))
    channel = _Channel(id=11, guild=GUILD, messages=[_message(1, "hello")])
    assert await service.sync_channel(channel) == 0  # "running": somebody else is on it

    after_restart = await start()
    assert await after_restart.sync_guild(SimpleNamespace(id=1, channels=[channel])) == 1


async def test_messages_with_some_of_the_words(start) -> None:
    service = await start()
    for number, text in enumerate(("gta 6 when", "the release was late", "the cat sat", "gta 6 trailer"), start=100):
        await service.enqueue_live_message(_message(number, text))
    assert await _found(service, "gta 6 release date") == []
    assert set(await _found(service, "gta 6 release date", any_word=True)) == {"100", "101", "103"}
    assert (await _found(service, "gta trailer", any_word=True))[0] == "103"  # the most words come first
