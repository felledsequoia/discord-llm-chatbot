"""A hung provider must not eat the budget its fallbacks need. [PA][REH]

Replays the 2026-07-28 14:39:02 text ladder from logs/bot.jsonl:

    nemotron-3-ultra   attempt 1  timeout 45.0s
    nemotron-3-ultra   attempt 2  timeout 45.0s   <-- 90s of a 120s budget
    laguna-s-2.1       429 x2                     (~0.2s)
    ling-3.0-flash     429 x2                     (~1.3s)
    deepseek-v4-pro    attempt 1, truncated to 25.8s of its 45s -> timed out
    => "Text fallback ladder failed after 7 attempt(s) in 120.00s
        (last_provider=unknown): TimeoutError: Per-item budget of 120.0s exceeded"

Two defects: the hung model was retried in place (a timeout has already proven
the window is too short), and the synthesized budget error dropped both the
provider attribution and the real last error.
"""

from __future__ import annotations

import asyncio

import pytest

from bot.enhanced_retry import EnhancedRetryManager, ProviderConfig
from bot.exceptions import APIError


def _text_ladder(mgr: EnhancedRetryManager) -> None:
    mgr.provider_configs["text"] = [
        ProviderConfig("openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free", timeout=45.0, max_attempts=2, base_delay=0.0, jitter=False),
        ProviderConfig("openrouter", "poolside/laguna-s-2.1:free", timeout=45.0, max_attempts=2, base_delay=0.0, jitter=False),
        ProviderConfig("openrouter", "nvidia/deepseek-v4-pro", timeout=45.0, max_attempts=2, base_delay=0.0, jitter=False),
    ]


class TestTimeoutDoesNotStarveFallbacks:
    async def test_timeout_falls_through_instead_of_retrying_in_place(self) -> None:
        mgr = EnhancedRetryManager()
        _text_ladder(mgr)
        attempts: list[str] = []

        def factory(provider_config):
            async def run():
                attempts.append(provider_config.model)
                if provider_config.model.startswith("nvidia/nemotron"):
                    await asyncio.sleep(30)  # hangs past its (shortened) window
                if "laguna" in provider_config.model:
                    raise APIError("Error code: 429 - Provider returned error")
                return "answer"

            return run

        # Shrink the ladder's clock so the test runs fast: 0.2s windows.
        for pc in mgr.provider_configs["text"]:
            pc.timeout = 0.2

        result = await mgr.run_with_fallback("text", factory, per_item_budget=5.0)

        assert result.success is True
        assert result.result == "answer"
        # The hung model gets exactly ONE window, not two.
        assert attempts.count("nvidia/nemotron-3-ultra-550b-a55b:free") == 1
        # The 429 also falls through immediately — a saturated model should yield
        # its budget to untried rungs, not wait for its window to reset.
        assert attempts.count("poolside/laguna-s-2.1:free") == 1
        assert attempts[-1] == "nvidia/deepseek-v4-pro"

    async def test_an_only_model_keeps_its_retries(self) -> None:
        """With no other model to ask, retrying is still the best move."""
        mgr = EnhancedRetryManager()
        mgr.provider_configs["text"] = [
            ProviderConfig("openrouter", "only-model", timeout=0.2, max_attempts=2, base_delay=0.0, jitter=False),
        ]
        attempts: list[str] = []

        def factory(provider_config):
            async def run():
                attempts.append(provider_config.model)
                if len(attempts) == 1:
                    await asyncio.sleep(30)
                return "recovered"

            return run

        result = await mgr.run_with_fallback("text", factory, per_item_budget=5.0)

        assert result.success is True
        assert attempts == ["only-model", "only-model"]

    @pytest.mark.parametrize("hedge_after", [0.0, 0.05])
    async def test_a_hang_of_the_last_model_ends_the_ladder(self, hedge_after: float) -> None:
        """Live gave a hung last picture model a second 60 s four times. It never answered; the user waited."""
        mgr = EnhancedRetryManager()
        mgr.provider_configs["text"] = [ProviderConfig("p", model, timeout=0.2, max_attempts=2, base_delay=0.0, jitter=False) for model in ("busy", "hung")]
        attempts: list[str] = []

        def factory(provider_config):
            async def run():
                attempts.append(provider_config.model)
                if provider_config.model == "busy":
                    raise APIError("Error code: 429 - Provider returned error")
                await asyncio.sleep(30)

            return run

        result = await mgr.run_with_fallback("text", factory, per_item_budget=5.0, hedge_after=hedge_after)

        assert not result.success
        assert attempts == ["busy", "hung"]
        assert not mgr.is_benched("p:hung")  # nothing better to ask instead

    async def test_opt_out_restores_in_place_retry(self, monkeypatch) -> None:
        monkeypatch.setenv("LADDER_TIMEOUT_SKIPS_RETRY", "0")
        mgr = EnhancedRetryManager()
        mgr.provider_configs["text"] = [
            ProviderConfig("openrouter", "hung", timeout=0.2, max_attempts=2, base_delay=0.0, jitter=False),
            ProviderConfig("openrouter", "good", timeout=0.2, max_attempts=1, base_delay=0.0, jitter=False),
        ]
        attempts: list[str] = []

        def factory(provider_config):
            async def run():
                attempts.append(provider_config.model)
                if provider_config.model == "hung":
                    await asyncio.sleep(30)
                return "ok"

            return run

        await mgr.run_with_fallback("text", factory, per_item_budget=5.0)

        assert attempts.count("hung") == 2

    async def test_rate_limit_falls_through_instead_of_retrying_in_place(self) -> None:
        """A 429 should yield its budget to untried rungs, not wait for the window to reset. [PA][CMV]"""
        mgr = EnhancedRetryManager()
        mgr.provider_configs["text"] = [
            ProviderConfig("openrouter", "saturated", timeout=0.2, max_attempts=2, base_delay=0.0, jitter=False),
            ProviderConfig("openrouter", "good", timeout=0.2, max_attempts=1, base_delay=0.0, jitter=False),
        ]
        attempts: list[str] = []

        def factory(provider_config):
            async def run():
                attempts.append(provider_config.model)
                if provider_config.model == "saturated":
                    raise APIError("Error code: 429 - Provider returned error")
                return "ok"

            return run

        result = await mgr.run_with_fallback("text", factory, per_item_budget=5.0)

        assert result.success is True
        assert result.result == "ok"
        # The saturated model gets exactly ONE attempt, not two.
        assert attempts.count("saturated") == 1
        assert attempts[-1] == "good"

    async def test_rate_limit_opt_out_restores_in_place_retry(self, monkeypatch) -> None:
        """LADDER_RATELIMIT_SKIPS_RETRY=0 restores old retry-same-model-on-429 behaviour."""
        monkeypatch.setenv("LADDER_RATELIMIT_SKIPS_RETRY", "0")
        mgr = EnhancedRetryManager()
        mgr.provider_configs["text"] = [
            ProviderConfig("openrouter", "saturated", timeout=0.2, max_attempts=2, base_delay=0.0, jitter=False),
            ProviderConfig("openrouter", "good", timeout=0.2, max_attempts=1, base_delay=0.0, jitter=False),
        ]
        attempts: list[str] = []

        def factory(provider_config):
            async def run():
                attempts.append(provider_config.model)
                if provider_config.model == "saturated":
                    raise APIError("Error code: 429 - Provider returned error")
                return "ok"

            return run

        await mgr.run_with_fallback("text", factory, per_item_budget=5.0)

        assert attempts.count("saturated") == 2


class TestBudgetErrorAttribution:
    async def test_budget_error_names_provider_and_real_cause(self) -> None:
        mgr = EnhancedRetryManager()
        mgr.provider_configs["text"] = [
            ProviderConfig("openrouter", "slow-a", timeout=0.3, max_attempts=2, base_delay=5.0, jitter=False),
        ]

        def factory(provider_config):
            async def run():
                await asyncio.sleep(30)

            return run

        result = await mgr.run_with_fallback("text", factory, per_item_budget=0.5)

        assert result.success is False
        # Was "unknown" — openai_backend renders this as last_provider=<...>
        assert result.provider_used == "openrouter:slow-a"
        assert getattr(result.error, "provider_key", None) == "openrouter:slow-a"
        msg = str(result.error)
        assert "Per-item budget" in msg
        assert "last error" in msg  # the real cause survives, not just "budget exceeded"
        assert "timed out" in msg.lower()
        assert result.error.__cause__ is not None


class TestHungRungIsBenched:
    """A hang costs a whole window, so the next message must not pay it again. [PA]"""

    @staticmethod
    def _ladder(mgr: EnhancedRetryManager) -> None:
        mgr.provider_configs["text"] = [
            ProviderConfig("openrouter", "hung", timeout=0.1, max_attempts=1, base_delay=0.0, jitter=False),
            ProviderConfig("openrouter", "good", timeout=0.1, max_attempts=1, base_delay=0.0, jitter=False),
        ]

    @staticmethod
    def _factory(attempts: list[str]):
        def factory(provider_config):
            async def run():
                attempts.append(provider_config.model)
                if provider_config.model == "hung":
                    await asyncio.sleep(30)
                return "ok"

            return run

        return factory

    async def test_next_message_skips_the_hung_model(self) -> None:
        mgr = EnhancedRetryManager()
        self._ladder(mgr)
        attempts: list[str] = []
        await mgr.run_with_fallback("text", self._factory(attempts), per_item_budget=5.0)
        await mgr.run_with_fallback("text", self._factory(attempts), per_item_budget=5.0)
        assert attempts == ["hung", "good", "good"]

    async def test_window_cut_short_by_the_budget_proves_nothing(self) -> None:
        mgr = EnhancedRetryManager()
        self._ladder(mgr)
        await mgr.run_with_fallback("text", self._factory([]), per_item_budget=0.03)
        assert not mgr.is_benched("openrouter:hung")

    def test_long_bench_applies_once(self, monkeypatch) -> None:
        monkeypatch.setenv("TIMEOUT_COOLDOWN_S", "600")
        monkeypatch.setenv("CIRCUIT_COOLDOWN_S", "60")
        mgr = EnhancedRetryManager()
        mgr.bench_after_timeout("p:m")
        breaker = mgr._get_circuit_breaker("p:m")
        assert breaker.cooldown_duration == 600
        breaker.last_failure_time -= 601
        assert not mgr.is_benched("p:m")
        assert breaker.cooldown_duration == 60

    @pytest.mark.parametrize(("took", "benched"), [(0.095, True), (0.0, False)])
    async def test_timeout_wrapped_by_the_backend_is_still_a_timeout(self, took: float, benched: bool) -> None:
        """The image path raises APIError("Request timeout ..."): the hung model got a second 60 s window."""
        mgr = EnhancedRetryManager()
        self._ladder(mgr)
        mgr.provider_configs["text"][0] = ProviderConfig("openrouter", "hung", timeout=0.1, max_attempts=2, base_delay=0.0, jitter=False)
        attempts: list[str] = []

        def factory(provider_config):
            async def run():
                attempts.append(provider_config.model)
                if provider_config.model == "hung":
                    await asyncio.sleep(took)
                    msg = "Request timeout after ~60100ms for model hung"
                    raise APIError(msg)
                return "ok"

            return run

        await mgr.run_with_fallback("text", factory, per_item_budget=5.0)
        assert attempts == ["hung", "good"]
        assert mgr.is_benched("openrouter:hung") is benched  # an early provider timeout is no proof of a hang
