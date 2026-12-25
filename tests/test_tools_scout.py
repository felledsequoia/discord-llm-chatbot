"""A small call next to the persona's decides whether a message needs a lookup. [IV][PA]"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from types import SimpleNamespace

import pytest

from bot import enhanced_retry, openrouter_quota
from bot.enhanced_retry import EnhancedRetryManager
from bot.tools import ToolContext, inference
from bot.tools import scout as scout_module
from bot.tools.registry import ALLOWED_TOOL_NAMES
from bot.tools.scout import LOOKUPS, scout
from bot.tools.types import ToolResult
from tests.waiting import until

HANG_S = 30.0
CFG = {
    "TOOLS_ENABLED": True,
    "TOOLS_MAX_ITERATIONS": 3,
    "TOOLS_TIMEOUT_S": 30.0,
    "TOOLS_HEDGE_AFTER_S": "0",
    "TOOLS_SCOUT_TIMEOUT_S": 0.3,
    "OPENAI_API_BASE": "https://openrouter.ai/api/v1",
    "TEXT_FALLBACK_MODELS": "nvidia|nim",
}


def _says(content=None, tool=None):
    calls = [SimpleNamespace(id="c1", function=SimpleNamespace(name=tool, arguments='{"symbol": "BTC"}'))] if tool else None
    message = SimpleNamespace(content=content, tool_calls=calls, reasoning=None, reasoning_details=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class _Chat:
    """``a:free`` speaks as the persona, NIM's ``nim`` is the scout and ``nim2`` its rival. Steps: (seconds, response or exception)."""

    def __init__(self, scout, persona, rival):
        self.steps = {"nim": list(scout), "nim2": list(rival), "a:free": list(persona)}
        self.asked: list[dict] = []
        self.cancelled: list[str] = []
        self.tools_run: list[str] = []

    async def create(self, **kwargs):
        self.asked.append(kwargs)
        name = kwargs["model"]
        delay, outcome = self.steps[name].pop(0)
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            self.cancelled.append(name)
            raise
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def requests(self, model):
        return [r for r in self.asked if r["model"] == model]


@pytest.fixture
def chat(monkeypatch):
    monkeypatch.setattr(enhanced_retry, "_retry_manager", EnhancedRetryManager())
    monkeypatch.setattr(inference, "_default_system_prompt", lambda cfg: "persona")
    openrouter_quota.reset()

    def install(*, scout=(), persona=(), rival=()):
        fake = _Chat(scout, persona, rival)
        client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
        monkeypatch.setattr(inference, "_client_for", lambda cfg, timeout: (client, "a:free"))
        monkeypatch.setattr(inference, "_provider_client", lambda prov, cfg, timeout: (client, prov))

        async def run(name, arguments, ctx):
            fake.tools_run.append(name)
            return ToolResult.success("BTC is 87,000 USD")

        monkeypatch.setattr(inference, "execute_tool", run)
        return fake

    yield install
    openrouter_quota.reset()


async def _send(prompt="whats btc at", context=None, **settings):
    return await inference.run_tool_conversation(prompt=prompt, ctx=ToolContext(), cfg={**CFG, **settings}, context=context)


async def test_persona_answers_from_the_lookup(chat):
    fake = chat(scout=[(0, _says(tool="get_price"))], persona=[(HANG_S, _says("made up")), (0, _says("87k"))])
    assert await _send() == "87k"
    assert fake.tools_run == ["get_price"]
    assert fake.cancelled == ["a:free"]  # the reply it began without the lookup
    call, result = fake.requests("a:free")[1]["messages"][-2:]
    assert call["tool_calls"][0]["function"]["name"] == "get_price"
    assert result["role"] == "tool" and "87,000" in result["content"]


async def test_small_talk_does_not_wait_for_the_scout(chat):
    fake = chat(scout=[(0.2, _says("no"))], persona=[(0.2, _says("yo"))])
    started = time.monotonic()
    assert await _send("yo") == "yo"
    assert time.monotonic() - started < 0.35
    assert len(fake.requests("a:free")) == 1 and not fake.tools_run


@pytest.mark.parametrize("step", [(HANG_S, _says(tool="get_price")), (0, RuntimeError("503")), (0, SimpleNamespace(choices=[]))])
async def test_scout_that_hangs_or_fails_changes_nothing(chat, step):
    fake = chat(scout=[step], persona=[(0, _says("yo"))])
    started = time.monotonic()
    assert await _send() == "yo"
    assert time.monotonic() - started < 1
    assert not fake.tools_run


PICK, NO = _says(tool="get_price"), _says("no")


@pytest.mark.parametrize(
    ("first", "second", "picked", "asked"),
    [
        ((0, RuntimeError("429")), (0, PICK), True, 2),
        ((HANG_S, NO), (0, PICK), True, 2),
        ((0.1, PICK), (0, NO), True, 2),  # the better model may still pick one
        ((0.1, NO), (HANG_S, PICK), False, 2),  # and its "no" is final
        ((0, RuntimeError("429")), (0, NO), False, 2),
        ((0, RuntimeError("429")), (0, RuntimeError("503")), False, 2),
        ((0, NO), (0, PICK), False, 1),
        ((0, PICK), (0, NO), True, 1),
    ],
)
async def test_second_model_scouts_when_the_first_fails_or_is_silent(chat, monkeypatch, first, second, picked, asked):
    """A few calls a minute are enough for a 429, and without a lookup the persona makes its facts up."""
    monkeypatch.setattr(scout_module, "RIVAL_AFTER_S", 0.03)
    fake = chat(scout=[first], rival=[second], persona=[(0.05, _says("made up")), (0, _says("87k"))])
    started = time.monotonic()
    out = await _send(TEXT_FALLBACK_MODELS="nvidia|nim,nvidia|nim2")
    assert (out, fake.tools_run) == (("87k", ["get_price"]) if picked else ("made up", []))
    assert len(fake.requests("nim")) + len(fake.requests("nim2")) == asked
    assert time.monotonic() - started < 0.25
    silent = [name for name, step in (("nim", first), ("nim2", second)) if step[0] == HANG_S]
    await until(lambda: set(silent) <= set(fake.cancelled))
    assert [name for name in fake.cancelled if name != "a:free"] == silent  # no call is left behind


async def test_scout_asks_a_withdrawn_model_only_once(chat):
    gone = RuntimeError("Error code: 404 - {'status': 404, 'title': 'Not Found', 'detail': \"Function 'f': Not found for account 'a'\"}")
    fake = chat(scout=[(0, gone), (0, gone)], rival=[(0, NO), (0, NO)], persona=[(0.05, _says("yo")), (0.05, _says("yo"))])
    for _ in range(2):
        assert await _send(TEXT_FALLBACK_MODELS="nvidia|nim,nvidia|nim2") == "yo"
    assert len(fake.requests("nim")) == 1
    assert len(fake.requests("nim2")) == 2


@pytest.mark.parametrize("tool", ["generate_image", "set_reminder", "send_voice_note", "rm_rf"])
async def test_scout_can_only_look_things_up(chat, tool):
    fake = chat(scout=[(0, _says(tool=tool))], persona=[(0, _says("yo"))])
    assert await _send() == "yo"
    assert not fake.tools_run


def test_lookups_neither_post_nor_save_nor_spend():
    assert LOOKUPS < ALLOWED_TOOL_NAMES
    assert not LOOKUPS & {"generate_image", "set_reminder", "send_voice_note", "check_ai_generated"}


async def test_scout_sees_the_question_and_the_end_of_the_chat_but_no_persona(chat):
    fake = chat(scout=[(0, _says("no"))], persona=[(0, _says("yo"))])
    await _send("what about eth", context="ancient " * 1000 + "sam: whats btc at")
    request = fake.requests("nim")[0]
    text = "\n".join(m["content"] for m in request["messages"])
    assert text.endswith("sam: whats btc at\nwhat about eth")
    assert "persona" not in text and len(text) < 4000
    assert {t["function"]["name"] for t in request["tools"]} == LOOKUPS


async def test_scout_is_told_which_year_it_is(chat):
    """Left to itself it looks for the newest film it remembers, and that one is years old."""
    fake = chat(scout=[(0, _says("no"))])
    await scout(fake.create, ["nim"], "is the latest avatar movie any good", None, datetime(2031, 5, 1), 1)
    directive = fake.requests("nim")[0]["messages"][0]["content"]
    assert "plus the year 2031" in directive and "{" not in directive


async def test_no_scout_when_off_or_without_nim_or_when_the_clock_is_known(chat):
    for prompt, settings in (("q", {"TOOLS_SCOUT_TIMEOUT_S": "0"}), ("q", {"TEXT_FALLBACK_MODELS": ""}), ("what time is it in tokyo", {})):
        fake = chat(persona=[(0, _says("yo"))])
        assert await _send(prompt, **settings) == "yo"
        assert not fake.requests("nim")


async def test_ordinary_flow_takes_over_when_no_model_is_left(chat):
    """The scout found a lookup, but every model that could phrase it is gone."""
    chat(scout=[(0.1, _says(tool="get_price")), (0, RuntimeError("503"))], persona=[(0, RuntimeError("502"))])
    assert await _send() is None


async def test_cancelled_message_stops_both_calls(chat):
    fake = chat(scout=[(HANG_S, _says("no"))], persona=[(HANG_S, _says("yo"))])
    message = asyncio.create_task(_send(TOOLS_SCOUT_TIMEOUT_S=HANG_S))
    await until(lambda: len(fake.asked) == 2)
    message.cancel()
    with pytest.raises(asyncio.CancelledError):
        await message
    await until(lambda: len(fake.cancelled) == 2)
    assert sorted(fake.cancelled) == ["a:free", "nim"]
