"""A model that hangs must not keep the user waiting while others could answer. [PA][REH]

In December one picture question sat through three calls that hung, up to 60 s each, and then
gave up. The tool loop already asked a second model after a few seconds; the ladder did not.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from bot import enhanced_retry
from bot.enhanced_retry import EnhancedRetryManager, ProviderConfig, ladder_hedge_after_s
from bot.exceptions import APIError

HANGS = 60.0


@pytest.fixture(autouse=True)
async def _no_call_outlives_its_test():
    yield
    late = list(enhanced_retry._late_walkers)
    for walker in late:
        walker.cancel()
    await asyncio.gather(*late, return_exceptions=True)


class _Models:
    """Models that answer after a while, or fail, as told."""

    def __init__(self, **plan) -> None:
        self.plan = plan
        self.asked: list[str] = []
        self.cancelled: list[str] = []

    def ask(self, rung: ProviderConfig):
        async def _call():
            self.asked.append(rung.model)
            outcome = self.plan[rung.model]
            if isinstance(outcome, Exception):
                raise outcome
            try:
                await asyncio.sleep(outcome)
            except asyncio.CancelledError:
                self.cancelled.append(rung.model)
                raise
            return f"from {rung.model}"

        return _call


def _ladder(*models: str, timeout: float = 5.0) -> EnhancedRetryManager:
    manager = EnhancedRetryManager()
    manager.provider_configs["text"] = [ProviderConfig("nvidia", model, timeout=timeout, max_attempts=1) for model in models]
    return manager


async def test_the_next_model_answers_while_the_first_hangs():
    models = _Models(slow=HANGS, quick=0.01)
    started = time.monotonic()
    result = await _ladder("slow", "quick").run_with_fallback("text", models.ask, per_item_budget=10, hedge_after=0.05)
    assert result.success
    assert result.result == "from quick"
    assert result.provider_used == "nvidia:quick"
    assert result.fallback_occurred
    assert time.monotonic() - started < 1


async def test_a_quick_first_model_is_the_only_one_asked():
    models = _Models(quick=0.01, other=0.01)
    result = await _ladder("quick", "other").run_with_fallback("text", models.ask, per_item_budget=10, hedge_after=0.5)
    assert result.result == "from quick"
    assert models.asked == ["quick"]
    assert not result.fallback_occurred


async def test_the_first_model_still_wins_when_it_is_faster_than_the_second():
    models = _Models(first=0.1, second=HANGS)
    result = await _ladder("first", "second").run_with_fallback("text", models.ask, per_item_budget=10, hedge_after=0.05)
    assert result.result == "from first"
    assert models.asked == ["first", "second"]


async def test_no_model_is_asked_twice():
    models = _Models(a=HANGS, b=APIError("Error code: 429 - busy"), c=HANGS, d=0.01)
    result = await _ladder("a", "b", "c", "d").run_with_fallback("text", models.ask, per_item_budget=10, hedge_after=0.05)
    assert result.result == "from d"
    assert models.asked == ["a", "b", "c", "d"]


async def test_the_model_that_hung_is_benched_although_nobody_waits_for_it():
    models = _Models(slow=HANGS, quick=0.01)
    manager = _ladder("slow", "quick", timeout=0.2)
    result = await manager.run_with_fallback("text", models.ask, per_item_budget=10, hedge_after=0.05)
    assert result.result == "from quick"
    assert not manager.is_benched("nvidia:slow")
    await asyncio.gather(*enhanced_retry._late_walkers)
    assert manager.is_benched("nvidia:slow")
    assert models.asked == ["slow", "quick"], "the late walker must not go on to other models"


async def test_a_late_answer_changes_nothing():
    models = _Models(late=0.15, quick=0.01)
    manager = _ladder("late", "quick")
    result = await manager.run_with_fallback("text", models.ask, per_item_budget=10, hedge_after=0.05)
    await asyncio.gather(*enhanced_retry._late_walkers)
    assert result.result == "from quick"
    assert not manager.is_benched("nvidia:late")


async def test_when_all_fail_the_last_error_is_reported():
    models = _Models(a=APIError("Error code: 503 - down"), b=APIError("Error code: 429 - busy"))
    result = await _ladder("a", "b").run_with_fallback("text", models.ask, per_item_budget=10, hedge_after=0.05)
    assert not result.success
    assert result.attempts == 2
    assert "429" in str(result.error)


async def test_when_the_reply_is_given_up_no_call_goes_on():
    models = _Models(a=HANGS, b=HANGS)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(_ladder("a", "b", timeout=HANGS).run_with_fallback("text", models.ask, per_item_budget=HANGS, hedge_after=0.05), timeout=0.2)
    await asyncio.sleep(0.01)
    assert sorted(models.cancelled) == ["a", "b"]


async def test_without_a_hedge_the_models_are_asked_one_by_one():
    models = _Models(slow=0.2, quick=0.01)
    result = await _ladder("slow", "quick").run_with_fallback("text", models.ask, per_item_budget=10)
    assert result.result == "from slow"
    assert models.asked == ["slow"]


@pytest.mark.parametrize(("value", "seconds"), [("3", 3.0), ("0", 0.0), ("-1", 0.0), ("soon", 8.0)])
def test_the_setting(monkeypatch, value, seconds):
    monkeypatch.setenv("LADDER_HEDGE_AFTER_S", value)
    assert ladder_hedge_after_s() == seconds
