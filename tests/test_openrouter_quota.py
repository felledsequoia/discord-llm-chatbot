"""OpenRouter shared free-quota bench: skip ":free" rungs straight to NVIDIA NIM [REH][PA]."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from bot import openrouter_quota
from bot.enhanced_retry import EnhancedRetryManager, ProviderConfig, _enforce_free_only
from bot.tools import ToolContext, inference

# Shape of the live error (2026-12-13), reset = 2026-12-14T00:00Z in ms.
QUOTA_429 = (
    "Error code: 429 - {'error': {'message': 'Rate limit exceeded: free-models-per-day-high-balance. ', "
    "'code': 429, 'metadata': {'headers': {'X-RateLimit-Limit': '1000', 'X-RateLimit-Remaining': '0', "
    "'X-RateLimit-Reset': '%d'}, 'limit_source': 'openrouter_free_tier_daily'}}}"
)
PLAIN_429 = "Error code: 429 - nvidia/x:free is temporarily rate-limited upstream"


def _quota_error(reset_s: float | None = None) -> RuntimeError:
    reset = reset_s if reset_s is not None else time.time() + 3600
    return RuntimeError(QUOTA_429 % int(reset * 1000))


@pytest.fixture(autouse=True)
def _clean_bench():
    openrouter_quota.reset()
    yield
    openrouter_quota.reset()


def test_quota_error_detection():
    assert openrouter_quota.is_quota_error(_quota_error())
    assert not openrouter_quota.is_quota_error(RuntimeError(PLAIN_429))
    assert not openrouter_quota.is_quota_error(RuntimeError("free-models-per-day mentioned without status"))


def test_free_model_scope():
    assert openrouter_quota.is_free_model("openrouter", "google/gemma-4-31b-it:free")
    assert openrouter_quota.is_free_model("openrouter", "openrouter/free")
    assert not openrouter_quota.is_free_model("openrouter", "openrouter/auto")  # that one bills
    assert not openrouter_quota.is_free_model("openrouter", "openai/gpt-4o-mini")
    assert not openrouter_quota.is_free_model("nvidia", "nvidia/nemotron-3-ultra-550b-a55b")


def test_bench_uses_reset_header():
    reset = time.time() + 1800
    until = openrouter_quota.note_quota_exhausted(_quota_error(reset))
    assert abs(until - int(reset)) <= 1
    assert openrouter_quota.is_benched("openrouter", "a:free")
    assert not openrouter_quota.is_benched("nvidia", "a")


def test_bench_falls_back_to_next_utc_midnight_on_bogus_reset():
    now = time.time()
    until = openrouter_quota.note_quota_exhausted(_quota_error(now + 10 * 86400))
    assert until == (now // 86400 + 1) * 86400


def _manager(ladder):
    mgr = EnhancedRetryManager()
    mgr.provider_configs["text"] = ladder
    mgr.circuit_breakers.clear()
    return mgr


def _factory(calls, outcomes):
    def factory(pc):
        async def run():
            calls.append(f"{pc.name}|{pc.model}")
            outcome = outcomes.get(pc.model)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        return run

    return factory


LADDER = [
    ProviderConfig("openrouter", "a:free", timeout=5, max_attempts=2),
    ProviderConfig("openrouter", "b:free", timeout=5, max_attempts=1),
    ProviderConfig("nvidia", "nim-model", timeout=5, max_attempts=1),
]


async def test_quota_429_skips_remaining_free_rungs_to_nim():
    calls: list[str] = []
    mgr = _manager(LADDER)
    res = await mgr.run_with_fallback("text", _factory(calls, {"a:free": _quota_error(), "nim-model": "ok"}), per_item_budget=10)
    assert res.success and res.result == "ok"
    assert calls == ["openrouter|a:free", "nvidia|nim-model"]  # no retry of a, no b

    calls.clear()
    res = await mgr.run_with_fallback("text", _factory(calls, {"nim-model": "ok"}), per_item_budget=10)
    assert res.success
    assert calls == ["nvidia|nim-model"]  # next request never touches :free rungs


async def test_non_free_openrouter_rung_still_tried_while_benched():
    openrouter_quota.note_quota_exhausted(_quota_error())
    calls: list[str] = []
    mgr = _manager([ProviderConfig("openrouter", "a:free", timeout=5), ProviderConfig("openrouter", "paid/model", timeout=5)])
    res = await mgr.run_with_fallback("text", _factory(calls, {"paid/model": "ok"}), per_item_budget=10)
    assert res.success and calls == ["openrouter|paid/model"]


async def test_all_free_ladder_while_benched_fails_fast_with_reason():
    openrouter_quota.note_quota_exhausted(_quota_error())
    calls: list[str] = []
    mgr = _manager(LADDER[:2])
    res = await mgr.run_with_fallback("text", _factory(calls, {}), per_item_budget=10)
    assert not res.success and calls == [] and res.attempts == 0
    assert "quota" in str(res.error)


async def test_plain_429_does_not_bench_other_free_rungs():
    calls: list[str] = []
    mgr = _manager(LADDER)
    outcomes = {"a:free": RuntimeError(PLAIN_429), "b:free": "ok"}
    res = await mgr.run_with_fallback("text", _factory(calls, outcomes), per_item_budget=10)
    assert res.success and calls[-1] == "openrouter|b:free"
    assert openrouter_quota.remaining_s() == 0


def test_nim_vision_rung_survives_free_only_filter(monkeypatch):
    monkeypatch.delenv("VISION_ALLOW_PAID_FALLBACK", raising=False)
    ladder = [ProviderConfig("openrouter", "x:free"), ProviderConfig("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b"), ProviderConfig("openrouter", "paid")]
    assert [pc.model for pc in _enforce_free_only(ladder)] == ["x:free", "nvidia/nemotron-3.5-super-vl-120b-a12b"]


# -- tool loop -------------------------------------------------------------

TOOL_CFG = {
    "TOOLS_ENABLED": True,
    "TOOLS_MAX_ITERATIONS": 2,
    "TOOLS_TIMEOUT_S": 30.0,
    "OPENAI_API_BASE": "https://openrouter.ai/api/v1",
    "TEXT_FALLBACK_MODELS": "openrouter|b:free,openrouter|c:free,nvidia|nim-model",
    "TOOLS_SCOUT_TIMEOUT_S": "0",  # tested in test_tools_scout.py
}


def _response(content):
    message = SimpleNamespace(content=content, tool_calls=None, reasoning=None, reasoning_details=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class _Completions:
    def __init__(self, outcomes):
        self.outcomes, self.calls = outcomes, []

    async def create(self, **kwargs):
        self.calls.append(kwargs["model"])
        outcome = self.outcomes[kwargs["model"]]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _install(monkeypatch, outcomes):
    primary = SimpleNamespace(chat=SimpleNamespace(completions=_Completions(outcomes)))
    nim = SimpleNamespace(chat=SimpleNamespace(completions=_Completions(outcomes)))
    routed: list[str] = []

    def provider_client(prov, cfg, timeout):
        routed.append(prov)
        return nim, prov

    monkeypatch.setattr(inference, "_client_for", lambda cfg, timeout: (primary, "a:free"))
    monkeypatch.setattr(inference, "_provider_client", provider_client)
    monkeypatch.setattr(inference, "_default_system_prompt", lambda cfg: "persona")
    return primary.chat.completions, nim.chat.completions, routed


def test_tool_candidates_drop_free_models_while_benched():
    assert inference._model_candidates(TOOL_CFG, "a:free") == ["a:free", "b:free", "c:free", "nvidia|nim-model"]
    openrouter_quota.note_quota_exhausted(_quota_error())
    assert inference._model_candidates(TOOL_CFG, "a:free") == ["nvidia|nim-model"]


async def test_tool_loop_quota_429_jumps_to_nim(monkeypatch):
    primary, nim, routed = _install(monkeypatch, {"a:free": _quota_error(), "nim-model": _response("knicks won")})
    out = await inference.run_tool_conversation(prompt="q", ctx=ToolContext(), cfg=TOOL_CFG)
    assert out == "knicks won"
    assert primary.calls == ["a:free"]  # b:free / c:free never tried
    assert nim.calls == ["nim-model"] and routed == ["nvidia"]


def test_nim_vl_calls_turn_thinking_off(monkeypatch):
    from bot.openai_backend import _nim_vl_thinking_off_extra_body

    monkeypatch.delenv("NIM_VL_THINKING", raising=False)
    assert _nim_vl_thinking_off_extra_body("nvidia", {}) == {"chat_template_kwargs": {"enable_thinking": False}}
    assert _nim_vl_thinking_off_extra_body("openrouter", {}) == {}
    assert _nim_vl_thinking_off_extra_body("nvidia", {"NIM_VL_THINKING": "1"}) == {}


def test_nim_thinking_off_applies_to_tool_rungs(monkeypatch):
    monkeypatch.delenv("NIM_THINKING", raising=False)
    monkeypatch.delenv("NIM_VL_THINKING", raising=False)
    assert inference._reasoning_extra_body({"OPENAI_API_BASE": "https://integrate.api.nvidia.com/v1"}) == {"chat_template_kwargs": {"enable_thinking": False}}
    assert inference._reasoning_extra_body({"OPENAI_API_BASE": "https://openrouter.ai/api/v1"}) == {}


async def test_nim_routed_tool_call_sends_thinking_off(monkeypatch):
    monkeypatch.delenv("NIM_THINKING", raising=False)
    sent: list[dict] = []

    class _Nim:
        async def create(self, **kwargs):
            sent.append(kwargs)
            return _response("ok")

    nim = SimpleNamespace(chat=SimpleNamespace(completions=_Nim()))
    monkeypatch.setattr(inference, "_provider_client", lambda prov, cfg, timeout: (nim, prov))
    routing = inference._routing_client(SimpleNamespace(), {}, 10)
    await routing.chat.completions.create(model="nvidia|m", messages=[])
    assert sent[0]["model"] == "m"
    assert sent[0]["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}


async def test_tool_loop_hung_model_moves_to_next_candidate(monkeypatch):
    import asyncio

    openrouter_quota.note_quota_exhausted(_quota_error())
    cfg = {**TOOL_CFG, "TEXT_FALLBACK_MODELS": "nvidia|slow,nvidia|fast", "TOOLS_CALL_TIMEOUT_S": 0.2}
    calls: list[str] = []

    class _Nim:
        async def create(self, **kwargs):
            calls.append(kwargs["model"])
            if kwargs["model"] == "slow":
                await asyncio.sleep(5)
            return _response("fast answer")

    nim = SimpleNamespace(chat=SimpleNamespace(completions=_Nim()))
    monkeypatch.setattr(inference, "_client_for", lambda c, t: (SimpleNamespace(), "a:free"))
    monkeypatch.setattr(inference, "_provider_client", lambda prov, c, t: (nim, prov))
    monkeypatch.setattr(inference, "_default_system_prompt", lambda c: "persona")
    out = await inference.run_tool_conversation(prompt="q", ctx=ToolContext(), cfg=cfg)
    assert out == "fast answer"
    assert calls == ["slow", "fast"]


async def test_tool_loop_tries_a_recently_hung_model_last(monkeypatch):
    """The next message starts with a model that works, but the hung one stays as a last resort. [PA][REH]"""
    from bot import enhanced_retry

    monkeypatch.setattr(enhanced_retry, "_retry_manager", EnhancedRetryManager())
    openrouter_quota.note_quota_exhausted(_quota_error())
    cfg = {**TOOL_CFG, "TEXT_FALLBACK_MODELS": "nvidia|slow,nvidia|fast"}
    assert inference._model_candidates(cfg, "") == ["nvidia|slow", "nvidia|fast"]
    inference._bench_hung("nvidia|slow", "openrouter")
    assert inference._model_candidates(cfg, "") == ["nvidia|fast", "nvidia|slow"]
