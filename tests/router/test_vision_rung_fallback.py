"""Image items: a failed VL rung must raise so the vision ladder reaches NIM. [REH]

Live 2026-12-14: a tweet thumbnail hit the OpenRouter free-quota 429 on the
first vision rung; the handler returned a failure string, the ladder logged
"Success ... after 1 attempts", and NIM was never tried.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot import openrouter_quota
from bot.enhanced_retry import EnhancedRetryManager, ProviderConfig
from bot.exceptions import VisionRungError
from bot.router import Router

QUOTA_429 = (
    "Error code: 429 - {'error': {'message': 'Rate limit exceeded: free-models-per-day-high-balance. ', "
    "'code': 429, 'metadata': {'headers': {'X-RateLimit-Limit': '1000', 'X-RateLimit-Remaining': '0', "
    "'X-RateLimit-Reset': '%d'}, 'limit_source': 'openrouter_free_tier_daily'}}}"
)


@pytest.fixture(autouse=True)
def _clean_bench():
    openrouter_quota.reset()
    yield
    openrouter_quota.reset()


def _router() -> Router:
    router = Router.__new__(Router)
    router.logger = MagicMock()
    router.config = {}
    return router


async def test_attachment_vl_error_raises_rung_error():
    attachment = SimpleNamespace(filename="x.jpg", save=AsyncMock())
    failed = SimpleNamespace(error=True, content="🔧 The vision service is temporarily unavailable.")
    with patch("bot.see.see_infer", AsyncMock(return_value=failed)), pytest.raises(VisionRungError):
        await _router()._process_image_from_attachment_with_model(attachment, "google/gemma:free")


async def test_attachment_vl_success_returns_analysis():
    attachment = SimpleNamespace(filename="x.jpg", save=AsyncMock())
    ok = SimpleNamespace(error=None, content="a cat")
    with patch("bot.see.see_infer", AsyncMock(return_value=ok)):
        out = await _router()._process_image_from_attachment_with_model(attachment, "nvidia/vl")
    assert "a cat" in out


async def test_vision_ladder_moves_past_failed_free_rung_to_nim():
    """Rung 1 fails with the quota 429 (noted by the backend) -> :free rungs skipped -> NIM answers."""
    calls: list[str] = []

    def factory(pc):
        async def run():
            calls.append(pc.model)
            if pc.model == "gemma:free":
                openrouter_quota.note_quota_exhausted(RuntimeError(QUOTA_429 % int((time.time() + 3600) * 1000)))
                raise VisionRungError("VL inference error: vision service temporarily unavailable")
            return "a cat"

        return run

    mgr = EnhancedRetryManager()
    mgr.provider_configs["vision"] = [
        ProviderConfig("openrouter", "gemma:free", timeout=5, max_attempts=1),
        ProviderConfig("openrouter", "other:free", timeout=5, max_attempts=1),
        ProviderConfig("nvidia", "nim-vl", timeout=5, max_attempts=1),
    ]
    mgr.circuit_breakers.clear()
    res = await mgr.run_with_fallback("vision", factory, per_item_budget=10)
    assert res.success and res.result == "a cat"
    assert calls == ["gemma:free", "nim-vl"]
