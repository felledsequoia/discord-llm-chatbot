"""A silent model in the tool loop gets rivals on NIM, and the first reply wins. [PA][REH]"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from bot import enhanced_retry, openrouter_quota
from bot.enhanced_retry import EnhancedRetryManager
from bot.tools import ToolContext, inference
from tests.waiting import until

HEDGE_S = 0.05
HANG_S = 30.0
THREE_NIM = "nvidia|nim,nvidia|nim2,nvidia|nim3"

# What NVIDIA answered on 2026-12-25 for nemotron-3-ultra, a model it still listed.
WITHDREW = RuntimeError("Error code: 404 - {'status': 404, 'title': 'Not Found', 'detail': \"Function '8c5526a6': Not found for account 'acct'\"}")

CFG = {
    "TOOLS_ENABLED": True,
    "TOOLS_MAX_ITERATIONS": 3,
    "TOOLS_TIMEOUT_S": 30.0,
    "TOOLS_CALL_TIMEOUT_S": 5.0,
    "TOOLS_HEDGE_AFTER_S": HEDGE_S,
    "TOOLS_SCOUT_TIMEOUT_S": "0",  # tested in test_tools_scout.py
    "OPENAI_API_BASE": "https://openrouter.ai/api/v1",
    "TEXT_FALLBACK_MODELS": "openrouter|b:free,nvidia|nim",
}


def _says(content=None, tool=None):
    calls = [SimpleNamespace(id="c1", function=SimpleNamespace(name=tool, arguments="{}"))] if tool else None
    message = SimpleNamespace(content=content, tool_calls=calls, reasoning=None, reasoning_details=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class _Models:
    """Scripted models: name -> [(seconds until the outcome, response or exception), ...]."""

    def __init__(self, script):
        self.script = {name: list(steps) for name, steps in script.items()}
        self.asked: list[str] = []
        self.cancelled: list[str] = []

    async def create(self, **kwargs):
        name = kwargs["model"]
        self.asked.append(name)
        delay, outcome = self.script[name].pop(0)
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            self.cancelled.append(name)
            raise
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.fixture
def scripted(monkeypatch):
    """Install scripted models: ``a:free`` leads, then ``b:free``, then NIM's ``nim``."""
    monkeypatch.setattr(enhanced_retry, "_retry_manager", EnhancedRetryManager())
    monkeypatch.setattr(inference, "_default_system_prompt", lambda cfg: "persona")
    openrouter_quota.reset()

    def install(**script):
        models = _Models({name.replace("_free", ":free"): steps for name, steps in script.items()})
        client = SimpleNamespace(chat=SimpleNamespace(completions=models))
        monkeypatch.setattr(inference, "_client_for", lambda cfg, timeout: (client, "a:free"))
        monkeypatch.setattr(inference, "_provider_client", lambda prov, cfg, timeout: (client, prov))
        return models

    yield install
    openrouter_quota.reset()


async def _send(**settings):
    return await inference.run_tool_conversation(prompt="q", ctx=ToolContext(), cfg={**CFG, **settings})


async def test_slow_model_loses_to_the_nim_rival(scripted):
    models = scripted(a_free=[(HANG_S, _says("too late"))], nim=[(0, _says("quick"))])
    started = time.monotonic()
    assert await _send() == "quick"
    assert time.monotonic() - started < 2
    assert models.asked == ["a:free", "nim"]  # not b:free: that would spend the daily quota twice


async def test_fast_model_gets_no_rival(scripted):
    models = scripted(a_free=[(0, _says("hi"))])
    assert await _send() == "hi"
    assert models.asked == ["a:free"]


async def test_no_second_openrouter_call_without_a_nim_rung(scripted):
    models = scripted(a_free=[(HEDGE_S * 4, _says("slow but fine"))])
    assert await _send(TEXT_FALLBACK_MODELS="openrouter|b:free") == "slow but fine"
    assert models.asked == ["a:free"]


async def test_hedging_can_be_switched_off(scripted):
    models = scripted(a_free=[(HEDGE_S * 4, _says("slow but fine"))])
    assert await _send(TOOLS_HEDGE_AFTER_S="0") == "slow but fine"
    assert models.asked == ["a:free"]


async def test_slow_model_still_answers_when_the_rival_fails(scripted):
    models = scripted(a_free=[(HEDGE_S * 4, _says("slow but fine"))], nim=[(0, RuntimeError("503"))])
    assert await _send() == "slow but fine"
    assert models.asked == ["a:free", "nim"]


async def test_rival_still_answers_when_the_slow_model_fails(scripted):
    models = scripted(a_free=[(HEDGE_S * 2, RuntimeError("502"))], nim=[(HEDGE_S * 4, _says("rival"))])
    assert await _send() == "rival"
    assert models.asked == ["a:free", "nim"]


async def test_next_model_is_asked_when_both_fail(scripted):
    models = scripted(a_free=[(HEDGE_S * 2, RuntimeError("502"))], nim=[(0, RuntimeError("503"))], b_free=[(0, _says("third"))])
    assert await _send() == "third"
    assert models.asked == ["a:free", "nim", "b:free"]


async def test_rival_is_cancelled_when_the_slow_model_wins(scripted):
    models = scripted(a_free=[(HEDGE_S * 3, _says("slow but fine"))], nim=[(HANG_S, _says("too late"))])
    assert await _send() == "slow but fine"
    await until(lambda: models.cancelled)
    assert models.cancelled == ["nim"]


async def test_hang_is_noticed_although_the_rival_answered(scripted):
    """Without this the next message, and the text ladder, would wait for the hung model again."""
    scripted(a_free=[(HANG_S, _says("too late"))], nim=[(0, _says("quick"))])
    assert await _send(TOOLS_CALL_TIMEOUT_S=0.3) == "quick"
    assert not inference._is_hung("a:free", "openrouter")
    await until(lambda: inference._is_hung("a:free", "openrouter"))
    assert inference._is_hung("a:free", "openrouter")


async def test_hung_nim_rung_is_no_rival(scripted):
    models = scripted(a_free=[(HEDGE_S * 4, _says("slow but fine"))])
    inference._bench_hung("nvidia|nim", "openrouter")
    assert await _send() == "slow but fine"
    assert models.asked == ["a:free"]


async def test_winner_leads_the_next_round(scripted):
    models = scripted(a_free=[(HANG_S, _says("too late"))], nim=[(0, _says(tool="get_current_time")), (0, _says("it is noon"))])
    assert await _send() == "it is noon"
    assert models.asked == ["a:free", "nim", "nim"]


async def test_late_failure_of_the_slow_model_does_not_end_the_turn(scripted):
    """The slow model times out while the winner is busy with the next round."""
    models = scripted(
        a_free=[(HANG_S, _says("too late"))],
        nim=[(0, _says(tool="get_current_time")), (0.4, _says("it is noon"))],
    )
    assert await _send(TOOLS_CALL_TIMEOUT_S=0.6, TOOLS_HEDGE_AFTER_S=0.3, TEXT_FALLBACK_MODELS="nvidia|nim") == "it is noon"
    assert models.asked == ["a:free", "nim", "nim"]


async def test_cancelled_message_stops_both_calls(scripted):
    models = scripted(a_free=[(HANG_S, _says("a"))], nim=[(HANG_S, _says("b"))])
    message = asyncio.create_task(_send())
    await until(lambda: len(models.asked) == 2)
    message.cancel()
    with pytest.raises(asyncio.CancelledError):
        await message
    await until(lambda: len(models.cancelled) == 2)
    assert sorted(models.cancelled) == ["a:free", "nim"]


async def test_a_withdrawn_rival_is_replaced_at_once(scripted):
    """Live, the second of two NIM models was gone, so a silent first model had no rival at all."""
    models = scripted(a_free=[(HANG_S, _says("too late"))], nim=[(0, WITHDREW)], nim2=[(0, _says("quick"))])
    started = time.monotonic()
    assert await _send(TEXT_FALLBACK_MODELS=THREE_NIM, TOOLS_HEDGE_AFTER_S=0.3) == "quick"
    assert time.monotonic() - started < 0.55  # not a second wait of 0.3 s
    assert models.asked == ["a:free", "nim", "nim2"]


async def test_a_withdrawn_model_is_not_asked_by_the_next_message(scripted):
    models = scripted(a_free=[(HANG_S, _says("late")), (HANG_S, _says("late"))], nim=[(0, WITHDREW)], nim2=[(0, _says("one")), (0, _says("two"))])
    assert await _send(TEXT_FALLBACK_MODELS=THREE_NIM) == "one"
    assert await _send(TEXT_FALLBACK_MODELS=THREE_NIM) == "two"
    assert models.asked == ["a:free", "nim", "nim2", "a:free", "nim2"]


async def test_a_silent_rival_gets_a_rival_too(scripted):
    models = scripted(a_free=[(HANG_S, _says("too late"))], nim=[(HANG_S, _says("too late"))], nim2=[(0, _says("quick"))])
    started = time.monotonic()
    assert await _send(TEXT_FALLBACK_MODELS=THREE_NIM) == "quick"
    assert time.monotonic() - started < 2
    assert models.asked == ["a:free", "nim", "nim2"]


async def test_the_quota_is_spent_and_the_first_nim_model_hangs(scripted):
    """The state of 2026-12-25: only NIM is left, and its second model is gone."""
    openrouter_quota.note_quota_exhausted(RuntimeError("Rate limit exceeded: free-models-per-day-high-balance"))
    models = scripted(nim=[(HANG_S, _says("too late"))], nim2=[(0, WITHDREW)], nim3=[(0, _says("quick"))])
    assert await _send(TEXT_FALLBACK_MODELS=THREE_NIM) == "quick"
    assert models.asked == ["nim", "nim2", "nim3"]


@pytest.mark.parametrize(("listed_as", "asked_as"), [("nvidia|", "nvidia|"), ("openrouter|", "")])
def test_benched_models_do_not_take_the_place_of_working_ones(scripted, listed_as, asked_as):
    scripted()
    cfg = {**CFG, "TEXT_FALLBACK_MODELS": ",".join(f"{listed_as}m{i}" for i in range(5))}
    assert inference._model_candidates(cfg, "a:free") == ["a:free", *(f"{asked_as}m{i}" for i in (0, 1, 2))]
    for gone in ("m0", "m1"):
        inference._bench_if_gone(f"{asked_as}{gone}", "openrouter", WITHDREW)
    assert inference._model_candidates(cfg, "a:free") == ["a:free", *(f"{asked_as}m{i}" for i in (2, 3, 4))]


def test_only_a_withdrawn_model_is_benched(scripted):
    """A model without tool support still answers on the text ladder, which shares the breaker."""
    scripted()
    for error in ("Error code: 404 - No endpoints found that support tool use.", "Error code: 503 - overloaded"):
        inference._bench_if_gone("nvidia|nim", "openrouter", RuntimeError(error))
        assert not inference._is_hung("nvidia|nim", "openrouter")
    inference._bench_if_gone("nvidia|nim", "openrouter", WITHDREW)
    assert inference._is_hung("nvidia|nim", "openrouter")
