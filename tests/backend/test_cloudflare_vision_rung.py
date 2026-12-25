"""Pictures keep being read when NVIDIA and OpenRouter both refuse them. [REH]

Live 2026-12-18..25: NVIDIA answered every picture with 503 "content safety
screening is temporarily unavailable", OpenRouter's free Google models were
rate-limited, and uploads asked OpenRouter for NVIDIA's model names. No rung
could answer, so nearly every picture went unread for a week.
"""

from __future__ import annotations

import contextlib
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot import openai_backend, reasoning_policy
from bot.enhanced_retry import EnhancedRetryManager, ProviderConfig, get_retry_manager
from bot.exceptions import APIError, VisionRungError
from bot.modality import InputItem, InputModality
from bot.router import Router

CF_MODEL = "@cf/google/gemma-4-26b-a4b-it"
CF_URL = "https://api.cloudflare.com/client/v4/accounts/acct123/ai/v1"
NIM_URL = "https://integrate.api.nvidia.com/v1"
CF_KEYS = {"CLOUDFLARE_ACCOUNT_ID": "acct123", "CLOUDFLARE_API_TOKEN": "cf-token", "CLOUDFLARE_VISION_MODEL": CF_MODEL}
SCREENING_503 = "Error code: 503 - {'error': {'message': 'content safety screening is temporarily unavailable'}}"
CF_QUOTA_429 = "Error code: 429 - {'errors': [{'message': 'you have used up your daily free allocation of 10,000 neurons', 'code': 4006}]}"
CF_BAD_KEY_401 = "Error code: 401 - {'success': False, 'errors': [{'code': 10000, 'message': 'Authentication error'}]}"


def _rungs(monkeypatch, *, discovery: str = "1", env_models: str = "nvidia|nim-vl", **config) -> list[ProviderConfig]:
    """The vision ladder a fresh manager builds from this config."""
    monkeypatch.setenv("VISION_AUTO_DISCOVERY", discovery)
    monkeypatch.setenv("VISION_FALLBACK_MODELS", env_models)
    monkeypatch.setattr("bot.vision.free_model_discovery.get_cached_free_vision_models", lambda: ["gemma:free"] if discovery == "1" else [])
    monkeypatch.setattr("bot.enhanced_retry._drop_quarantined", lambda ladder: ladder)
    monkeypatch.setattr("bot.enhanced_retry.load_config", lambda: config)
    return EnhancedRetryManager().provider_configs["vision"]


def _ladder(monkeypatch, **config) -> list[str]:
    return [f"{pc.name}|{pc.model}" for pc in _rungs(monkeypatch, **config)]


def test_cloudflare_leads_the_ladder_when_its_keys_are_set(monkeypatch) -> None:
    assert _ladder(monkeypatch, **CF_KEYS) == [f"cloudflare|{CF_MODEL}", "openrouter|gemma:free", "nvidia|nim-vl"]


@pytest.mark.parametrize("missing", ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"])
def test_no_cloudflare_rung_without_both_keys(monkeypatch, missing) -> None:
    assert _ladder(monkeypatch, **{**CF_KEYS, missing: ""}) == ["openrouter|gemma:free", "nvidia|nim-vl"]


def test_cloudflare_rung_can_be_switched_off(monkeypatch) -> None:
    assert _ladder(monkeypatch, **{**CF_KEYS, "CLOUDFLARE_VISION_MODEL": "off"}) == ["openrouter|gemma:free", "nvidia|nim-vl"]


def test_env_ladder_decides_where_a_cloudflare_rung_goes(monkeypatch) -> None:
    assert _ladder(monkeypatch, env_models="nvidia|nim-vl,cloudflare|@cf/other", **CF_KEYS) == ["openrouter|gemma:free", "nvidia|nim-vl", "cloudflare|@cf/other"]


def test_env_ladder_stays_exact_when_discovery_is_off(monkeypatch) -> None:
    assert _ladder(monkeypatch, discovery="0", **CF_KEYS) == ["nvidia|nim-vl"]


def test_a_long_description_is_not_cut_off(monkeypatch) -> None:
    """Live 2026-12-25: a wide screenshot takes Cloudflare 15-31 s. It got 20, and then the only model that worked was benched."""
    monkeypatch.setenv("VISION_FALLBACK_TIMEOUTS", "12.0,15.0,18.0")  # as in .env.example
    slowest_live_read_s = 47.5  # of 42
    assert _rungs(monkeypatch, **CF_KEYS)[0].timeout > slowest_live_read_s


@pytest.fixture
def backend(monkeypatch, tmp_path):
    """Real backend and ladder, fake HTTP client. ``errors`` maps a model to the error it raises."""
    prompt = tmp_path / "vl.txt"
    prompt.write_text("You describe images.", encoding="utf-8")
    config: dict[str, Any] = {**CF_KEYS, "OPENAI_API_KEY": "or-key", "OPENROUTER_API_KEY": "or-key", "OPENAI_API_BASE": "https://openrouter.ai/api/v1", "NVIDIA_NIM_API_KEY": "nim-key", "NVIDIA_NIM_API_BASE": NIM_URL}
    config |= {"VL_PROMPT_FILE": str(prompt), "VISION_PER_ITEM_BUDGET": 10.0, "TEMPERATURE": 0.1}
    calls: list[SimpleNamespace] = []
    errors: dict[str, str] = {}

    def client(**ctor):
        async def create(**kwargs):
            calls.append(SimpleNamespace(url=str(ctor["base_url"]), key=ctor["api_key"], model=kwargs["model"], body=kwargs.get("extra_body")))
            if kwargs["model"] in errors:
                raise RuntimeError(errors[kwargs["model"]])
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="a cat"))], usage=None)

        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    monkeypatch.setattr(openai_backend, "load_config", lambda: config)
    monkeypatch.setattr("bot.ai_backend.load_config", lambda: config)
    monkeypatch.setattr(openai_backend, "get_base64_image", AsyncMock(return_value="data:image/png;base64,AAAA"))
    monkeypatch.setattr(openai_backend, "_make_openai_async_client", client)
    monkeypatch.setattr(openai_backend, "_safe_aclose_openai_client", AsyncMock())
    reasoning_policy.reset()
    mgr = get_retry_manager()
    monkeypatch.setitem(mgr.provider_configs, "vision", [ProviderConfig(n, m, timeout=2.0, max_attempts=1) for n, m in (("cloudflare", CF_MODEL), ("cloudflare", "@cf/second"), ("nvidia", "nim-vl"))])
    monkeypatch.setattr(mgr, "circuit_breakers", {})
    return SimpleNamespace(calls=calls, errors=errors)


async def test_cloudflare_gets_its_own_url_key_and_no_thinking(backend) -> None:
    result = await openai_backend.generate_vl_response("x.png")
    assert result["text"] == "a cat"
    [call] = backend.calls
    assert (call.url, call.key, call.model) == (CF_URL, "cf-token", CF_MODEL)
    assert call.body == {"chat_template_kwargs": {"enable_thinking": False}}


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("override", [None, f"cloudflare|{CF_MODEL}"])
async def test_account_id_stays_out_of_the_logs(backend, caplog, override, fails) -> None:
    caplog.set_level(logging.DEBUG)
    if fails:
        backend.errors.update(dict.fromkeys((CF_MODEL, "@cf/second", "nim-vl"), SCREENING_503))
    result = None
    with contextlib.suppress(APIError):
        result = await openai_backend.generate_vl_response("x.png", model_override=override)
    assert backend.calls[0].url == CF_URL
    assert "vl.final" in caplog.text
    assert "acct123" not in caplog.text + str(result)


async def test_spent_cloudflare_quota_falls_through_to_nim(backend) -> None:
    backend.errors.update({CF_MODEL: CF_QUOTA_429, "@cf/second": CF_QUOTA_429})
    result = await openai_backend.generate_vl_response("x.png")
    assert (result["text"], result["model"]) == ("a cat", "nim-vl")


async def test_rejected_key_skips_that_provider_only(backend) -> None:
    """One bad key used to end the whole ladder."""
    backend.errors[CF_MODEL] = CF_BAD_KEY_401
    result = await openai_backend.generate_vl_response("x.png")
    assert result["text"] == "a cat"
    assert [c.model for c in backend.calls] == [CF_MODEL, "nim-vl"]


def _upload() -> tuple[Router, InputItem]:
    router = Router.__new__(Router)
    router.logger, router.config, router.bot = MagicMock(), {}, SimpleNamespace()

    async def save(path) -> None:
        with open(path, "wb") as f:
            f.write(b"not really a picture")

    return router, InputItem(source_type="attachment", payload=SimpleNamespace(filename="cat.png", save=save), order_index=0)


@pytest.mark.parametrize(
    ("provider", "model", "url", "key"), [("nvidia", "nim-vl", NIM_URL, "nim-key"), ("cloudflare", CF_MODEL, CF_URL, "cf-token"), ("openrouter", "gemma:free", "https://openrouter.ai/api/v1", "or-key")]
)
async def test_uploaded_picture_asks_the_rungs_own_provider(backend, provider, model, url, key) -> None:
    """NIM rungs were sent to OpenRouter: 400 "nvidia/... is not a valid model ID"."""
    router, item = _upload()
    out = await router._handle_item_with_provider(item, InputModality.SINGLE_IMAGE, ProviderConfig(provider, model))
    assert "a cat" in out
    [call] = backend.calls
    assert (call.url, call.key, call.model) == (url, key, model)


async def test_uploaded_picture_moves_on_when_a_rung_fails(backend) -> None:
    router, item = _upload()
    backend.errors["nim-vl"] = SCREENING_503
    with pytest.raises(VisionRungError):
        await router._handle_item_with_provider(item, InputModality.SINGLE_IMAGE, ProviderConfig("nvidia", "nim-vl"))
