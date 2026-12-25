"""What the chat history keeps, what it forgets, and what a reader of the file can see. [SFT][REH]"""

from __future__ import annotations

import asyncio
import stat
from types import SimpleNamespace
from unittest.mock import MagicMock

import discord
import pytest

from bot.action import BotAction
from bot.core.bot import LLMBot
from bot.memory import enhanced_context_manager as store_module
from bot.memory.enhanced_context_manager import EnhancedContextManager

BOT, SAM, KIM = 999, 11, 22
NAMES = {BOT: "ronin", SAM: "sam smith", KIM: "kim lee"}


def _channel(channel_id: int = 5, *, dm_with: int | None = None):
    channel = MagicMock(spec=discord.DMChannel if dm_with else discord.TextChannel, id=channel_id)
    if dm_with:
        channel.recipient = SimpleNamespace(id=dm_with)
    else:
        channel.parent = None
    return channel


def _open(tmp_path) -> EnhancedContextManager:
    """The store as a freshly started bot opens it."""
    bot = SimpleNamespace(get_user=lambda uid: SimpleNamespace(display_name=NAMES[uid]))
    return EnhancedContextManager(bot, filepath=str(tmp_path / "chats.json"), history_window=10)


def _message(text: str, author: int, message_id: int, channel=None, *, to=None, attachments=()):
    channel = channel or _channel()
    return SimpleNamespace(
        id=message_id,
        content=text,
        author=SimpleNamespace(id=author, display_name=NAMES[author], mention=f"<@{author}>", bot=author == BOT),
        channel=channel,
        guild=None if isinstance(channel, discord.DMChannel) else SimpleNamespace(id=7),
        reference=SimpleNamespace(message_id=to.id, resolved=to) if to else None,
        attachments=list(attachments),
        created_at=discord.utils.utcnow(),
    )


async def _say(store, text: str, author: int, message_id: int, channel=None, *, to=None, attachments=()):
    """Store a message as bot.core does; ``to`` is the message it answers."""
    message = _message(text, author, message_id, channel, to=to, attachments=attachments)
    if author == BOT:
        await store.append_message(message, role="bot", asker=to.author)
    else:
        await store.append_message(message)
    return message


def _texts(store) -> list[str]:
    return [entry.content for entries in store.memory.values() for entry in entries]


async def _two_people_talk(store) -> None:
    pizza = await _say(store, "i hate pizza", SAM, 1)
    await _say(store, "no pizza for you then", BOT, 2, to=pizza)
    train = await _say(store, "my train is late", KIM, 3)
    await _say(store, "take the bus", BOT, 4, to=train)


async def test_the_file_shows_nothing_of_the_chat(tmp_path) -> None:
    store = _open(tmp_path)
    photo = SimpleNamespace(filename="holiday.png", content_type="image/png", url="https://cdn.example.org/holiday.png")
    message = await _say(store, "look at https://example.org/secret-plan", SAM, 1, attachments=[photo])
    await store.attach_derived_notes(message, [{"kind": "image", "label": "beach photo", "text": "two people swim"}])
    assert await store.flush_if_dirty()

    on_disk = (tmp_path / "chats.json").read_text()
    # Each has a sign that the encrypted text can't have: "sam" alone came up in it by chance.
    for private in ("look at", "example.org", "sam smith", "holiday.png", "beach photo", "people swim"):
        assert private not in on_disk
    assert stat.S_IMODE((tmp_path / "chats.key").stat().st_mode) == 0o600


async def test_a_restart_keeps_the_chat(tmp_path) -> None:
    store = _open(tmp_path)
    await _two_people_talk(store)
    await store.flush_if_dirty()
    assert _texts(_open(tmp_path)) == ["i hate pizza", "no pizza for you then", "my train is late", "take the bus"]


async def test_without_its_key_the_chat_is_gone_but_opt_outs_stay(tmp_path) -> None:
    store = _open(tmp_path)
    await _two_people_talk(store)
    await store.set_privacy_opt_out(SAM)
    (tmp_path / "chats.key").unlink()

    reopened = _open(tmp_path)
    assert _texts(reopened) == []  # and no unreadable text handed to the model as chat
    assert reopened.is_privacy_opted_out(SAM)
    assert not reopened.is_privacy_opted_out(KIM)


async def test_opting_out_forgets_the_person_and_the_answers_to_them(tmp_path) -> None:
    store = _open(tmp_path)
    await _two_people_talk(store)
    assert await store.set_privacy_opt_out(SAM) is True

    for current in (store, _open(tmp_path)):  # at once, on disk too
        assert _texts(current) == ["my train is late", "take the bus"]


async def test_someone_who_opted_out_is_not_stored_again(tmp_path) -> None:
    store = _open(tmp_path)
    await store.set_privacy_opt_out(SAM)
    question = await _say(store, "how do i cook rice", SAM, 1)
    await _say(store, "boil it, sam", BOT, 2, to=question)
    await _say(store, "good tip", KIM, 3, to=question)  # her own words, whoever she answers
    assert _texts(store) == ["good tip"]

    await store.set_privacy_opt_out(SAM, False)
    await _say(store, "keep this", SAM, 4)
    assert _texts(store) == ["good tip", "keep this"]
    assert not _open(tmp_path).is_privacy_opted_out(SAM)


async def test_opting_out_in_a_dm_forgets_the_whole_dm(tmp_path) -> None:
    store, dm = _open(tmp_path), _channel(6, dm_with=SAM)
    hello = await _say(store, "hi", SAM, 1, dm)
    await _say(store, "hey sam", BOT, 2, dm, to=hello)
    await store.set_privacy_opt_out(SAM)
    await _say(store, "still here, sam", BOT, 3, dm, to=hello)
    assert _texts(store) == []


async def test_an_answer_is_forgotten_even_when_its_question_is_no_longer_stored(tmp_path) -> None:
    store = _open(tmp_path)
    question = await _say(store, "is this mole normal", SAM, 1)
    await _say(store, "see a doctor, sam", BOT, 2, to=question)
    for n in range(9):  # ten are kept, so this pushes out the question but not the answer
        await _say(store, f"kim {n}", KIM, 10 + n)
    assert _texts(store)[0] == "see a doctor, sam"

    await store.set_privacy_opt_out(SAM)
    assert "see a doctor, sam" not in _texts(store)


@pytest.mark.parametrize(
    ("answer", "question_deleted"),
    [("boil it", False), ("rice needs water. " * 200, False), ("boil it", True)],
    ids=["one post", "several posts", "question deleted"],
)
async def test_however_an_answer_is_sent_it_belongs_to_the_asker(tmp_path, answer: str, question_deleted: bool) -> None:
    """Only the first post of a long answer is a Discord reply; with the question deleted, none is."""
    channel, posts = _channel(), []

    async def post(content: str, **_kwargs):
        posts.append(content)
        return _message(content, BOT, 100 + len(posts), channel)

    async def reply(**kwargs):
        if question_deleted:
            raise discord.HTTPException(MagicMock(status=400, reason="Bad Request"), {"code": 10008, "message": "Unknown Message"})
        return await post(**kwargs)

    question = _message("how do i cook rice", SAM, 1, channel)
    question.mentions, question.reply, channel.send = [], reply, post
    bot = LLMBot(command_prefix="!", intents=discord.Intents.none(), config={})
    bot.enhanced_context_manager = store = _open(tmp_path)

    await bot._execute_action(question, BotAction(content=answer))
    assert _texts(store) == posts
    assert (len(posts) > 1) == (len(answer) > 2000)

    await store.set_privacy_opt_out(SAM)
    await bot._execute_action(question, BotAction(content=answer))
    assert _texts(store) == []


async def test_reset_forgets_this_chat_only(tmp_path) -> None:
    store = _open(tmp_path)
    here = await _say(store, "in five", SAM, 1)
    await _say(store, "in six", SAM, 2, _channel(6))
    await store.flush_if_dirty()

    await store.reset_context(here)
    for current in (store, _open(tmp_path)):  # at once, on disk too
        assert _texts(current) == ["in six"]


async def test_dms_stay_off_the_disk(tmp_path) -> None:
    store = _open(tmp_path)
    await _say(store, "between us", SAM, 1, _channel(6, dm_with=SAM))
    await _say(store, "for everyone", SAM, 2)
    await store.flush_if_dirty()
    assert _texts(_open(tmp_path)) == ["for everyone"]


async def test_a_failed_save_is_tried_again(tmp_path, monkeypatch) -> None:
    store, write = _open(tmp_path), store_module.write_json_atomic

    async def disk_full(path, data) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(store_module, "write_json_atomic", disk_full)
    assert await store.set_privacy_opt_out(SAM) is False  # in effect, but not on disk
    assert store.is_privacy_opted_out(SAM)

    monkeypatch.setattr(store_module, "write_json_atomic", write)
    assert await store.flush_if_dirty() is True
    assert _open(tmp_path).is_privacy_opted_out(SAM)


async def test_a_new_message_never_waits_for_a_save(tmp_path, monkeypatch) -> None:
    store, write = _open(tmp_path), store_module.write_json_atomic
    writing, disk_ready = asyncio.Event(), asyncio.Event()

    async def slow_disk(path, data) -> None:
        writing.set()
        await disk_ready.wait()
        await write(path, data)

    monkeypatch.setattr(store_module, "write_json_atomic", slow_disk)
    await _say(store, "first", SAM, 1)
    save = asyncio.create_task(store.flush_if_dirty())
    await writing.wait()
    await asyncio.wait_for(_say(store, "second", KIM, 2), timeout=1)
    disk_ready.set()
    assert await save
    assert _texts(_open(tmp_path)) == ["first"]

    assert await store.flush_if_dirty()  # the second message is still owed
    assert _texts(_open(tmp_path)) == ["first", "second"]


async def test_an_older_save_never_undoes_an_opt_out(tmp_path, monkeypatch) -> None:
    store, write = _open(tmp_path), store_module.write_json_atomic
    writing, disk_ready = asyncio.Event(), asyncio.Event()

    async def first_save_is_slow(path, data) -> None:
        if not writing.is_set():
            writing.set()
            await disk_ready.wait()
        await write(path, data)

    monkeypatch.setattr(store_module, "write_json_atomic", first_save_is_slow)
    await _say(store, "first", SAM, 1)
    save = asyncio.create_task(store.flush_if_dirty())
    await writing.wait()
    opt_out = asyncio.create_task(store.set_privacy_opt_out(SAM))
    await asyncio.wait({opt_out}, timeout=0.2)
    disk_ready.set()
    assert await asyncio.gather(save, opt_out) == [True, True]

    reopened = _open(tmp_path)
    assert _texts(reopened) == []
    assert reopened.is_privacy_opted_out(SAM)


async def test_memory_only_mode_leaves_no_files(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IN_MEMORY_CONTEXT_ONLY", "true")
    store = _open(tmp_path)
    await _two_people_talk(store)
    assert await store.set_privacy_opt_out(SAM) is False  # lasts until the restart
    assert _texts(store) == ["my train is late", "take the bus"]
    assert list(tmp_path.iterdir()) == []
