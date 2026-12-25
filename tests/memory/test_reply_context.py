"""The tool path answers with the same knowledge as the ordinary path. [REH][CA]

Nearly every plain text reply goes through ``Router._maybe_answer_with_tools``. It used to get
only the local block (reply chain, thread, ambient), so a plain mention was answered as if the
chat had just begun, and nobody's saved memories were used. These tests run the real hook and the
real context store and look at the messages the model is sent.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from bot.memory.enhanced_context_manager import EnhancedContextManager
from bot.router import Router
from bot.tools import inference

BOT_ID, SAM, KIM = 999, 11, 22
NAMES = {SAM: "sam", KIM: "kim"}


def _channel(channel_id: int = 5, *, dm: bool = False):
    channel = MagicMock(spec=discord.DMChannel if dm else discord.TextChannel, id=channel_id)
    if not dm:
        channel.parent = None
    return channel


def _message(text: str, author: int = SAM, message_id: int = 1, channel=None, *, hours_ago: float = 0):
    channel = channel or _channel()
    guild = None if isinstance(channel, discord.DMChannel) else SimpleNamespace(id=7)
    return SimpleNamespace(
        id=message_id,
        content=text,
        # A server nickname: the history knows people by their account name instead.
        author=SimpleNamespace(id=author, display_name=f"nick-{author}", name=NAMES.get(author, "bot")),
        channel=channel,
        guild=guild,
        reference=None,
        attachments=[],
        created_at=discord.utils.utcnow() - timedelta(hours=hours_ago),
    )


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A bot with a real context store, and the messages each model call was sent."""
    monkeypatch.setenv("USE_ENHANCED_CONTEXT", "true")
    bot = SimpleNamespace(get_user=lambda uid: SimpleNamespace(display_name=NAMES[uid]) if uid in NAMES else None)
    bot.enhanced_context_manager = EnhancedContextManager(bot, filepath=str(tmp_path / "ctx.json"), history_window=10)
    memories = AsyncMock(return_value="")
    monkeypatch.setattr("bot.memory.reply_context.build_memory_prompt_block", memories)
    sent: list[list[dict]] = []

    async def create(**kwargs):
        sent.append(kwargs["messages"])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=None, reasoning=None, reasoning_details=None))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(inference, "_client_for", lambda cfg, timeout: (client, "test-model"))
    monkeypatch.setattr(inference, "_default_system_prompt", lambda cfg: "persona")
    router = SimpleNamespace(config={"TOOLS_ENABLED": True}, bot=bot, logger=logging.getLogger("test"), get_dispatch_metadata=lambda _id: {})

    async def ask(message, local_block: str = "", *, meanwhile=()) -> str:
        for stored in (message, *meanwhile):  # as bot.core does, before the reply
            await bot.enhanced_context_manager.append_message(stored)
        assert (await Router._maybe_answer_with_tools(router, message.content, message, local_block)).content
        assert sent[-1][-1] == {"role": "user", "content": message.content}
        return "\n".join(m["content"] for m in sent[-1][:-1])

    return SimpleNamespace(store=bot.enhanced_context_manager, router=router, memories=memories, ask=ask)


async def _guitars(chat) -> None:
    await chat.store.append_message(_message("recommend me cheap guitars", SAM, 1))
    await chat.store.append_message(_message("yamaha, squier, ibanez", BOT_ID, 2), role="bot")


async def test_plain_follow_up_sees_the_chat_so_far(chat):
    await _guitars(chat)
    told = await chat.ask(_message("whats wrong with the second one", SAM, 3))
    assert "[sam]: recommend me cheap guitars\n[bot]: yamaha, squier, ibanez" in told
    assert "second one" not in told  # the question itself is sent once


async def test_the_model_knows_which_person_is_asking(chat):
    await chat.store.append_message(_message("my cat is called Miso", SAM, 1))
    await chat.store.append_message(_message("mine is called Biscuit", KIM, 2))
    assert (await chat.ask(_message("whats my cat called", KIM, 3))).endswith("(The message below is from kim.)")


async def test_what_others_say_meanwhile_is_not_history(chat):
    await _guitars(chat)
    told = await chat.ask(_message("and the third", SAM, 3), meanwhile=[_message("how do i boil an egg", KIM, 4)])
    assert "squier" in told
    assert "boil" not in told


@pytest.mark.parametrize(("hours_ago", "remembered"), [(3.5, True), (4.5, False)])
@pytest.mark.parametrize("dm", [False, True])
async def test_an_old_topic_does_not_come_back(chat, hours_ago, remembered, dm):
    channel = _channel(dm=dm)
    await chat.store.append_message(_message("recommend me cheap guitars", SAM, 1, channel, hours_ago=hours_ago))
    told = await chat.ask(_message("what do you think", SAM, 2, channel))
    assert ("guitars" in told) is remembered
    assert ("PREVIOUS_CONVERSATION" in told) is remembered


async def test_first_message_in_a_channel_has_no_history(chat):
    assert "PREVIOUS_CONVERSATION" not in await chat.ask(_message("yo", SAM, 1))


async def test_local_block_stands_alone(chat):
    await _guitars(chat)
    told = await chat.ask(_message("agreed", SAM, 3), "[kim]: the reply chain")
    assert "the reply chain" in told
    assert "squier" not in told


async def test_ambient_reply_never_gets_the_rolling_history(chat):
    await _guitars(chat)
    chat.router.get_dispatch_metadata = lambda _id: {"ambient": True}
    assert "squier" not in await chat.ask(_message("nice weather", SAM, 3))


async def test_history_switch_is_respected(chat, monkeypatch):
    await _guitars(chat)
    monkeypatch.setenv("USE_ENHANCED_CONTEXT", "false")
    assert "squier" not in await chat.ask(_message("and the third", SAM, 3))


async def test_saved_memories_reach_the_model_with_and_without_a_local_block(chat):
    chat.memories.return_value = "What you know:\n- plays bass"
    assert "- plays bass" in await chat.ask(_message("what should i buy", SAM, 1))
    assert "- plays bass" in await chat.ask(_message("what should i buy", SAM, 2), "[kim]: the reply chain")
    assert chat.memories.await_args.kwargs["user_id"] == str(SAM)


async def test_failed_memory_lookup_does_not_cost_the_reply(chat):
    await _guitars(chat)
    chat.memories.side_effect = RuntimeError("store is locked")
    assert "squier" in await chat.ask(_message("and the third", SAM, 3))


async def test_bot_remembers_its_own_words_in_a_dm(chat):
    mine, other = _channel(1, dm=True), _channel(2, dm=True)
    await chat.store.append_message(_message("tell me a colour", SAM, 1, mine))
    await chat.store.append_message(_message("green", BOT_ID, 2, mine), role="bot")
    await chat.store.append_message(_message("purple", BOT_ID, 3, other), role="bot")
    told = await chat.ask(_message("what did you say", SAM, 4, mine))
    assert "[bot]: green" in told
    assert "purple" not in told


async def test_empty_bot_turns_are_left_out(chat):
    await chat.store.append_message(_message("draw a cat", SAM, 1))
    await chat.store.append_message(_message("", BOT_ID, 2), role="bot")  # a picture with no text
    assert "[bot]:" not in await chat.ask(_message("nice", SAM, 3))
