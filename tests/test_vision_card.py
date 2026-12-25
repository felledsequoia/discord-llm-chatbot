"""The card that says how a picture request went."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.router import Router
from bot.vision.money import Money
from bot.vision.types import VisionError, VisionErrorType, VisionJob, VisionJobState, VisionProvider, VisionRequest, VisionResponse, VisionTask


def _job(**fields) -> VisionJob:
    request = VisionRequest(task=VisionTask.TEXT_TO_IMAGE, prompt="a ferry", user_id="5")
    return VisionJob(job_id="abcdef123456", request=request, state=VisionJobState.FAILED, **fields)


async def test_a_failed_card_says_why_and_who_asked(monkeypatch) -> None:
    """The reason was read from a field that does not exist, and the bot was named as the person asking."""
    edit = AsyncMock()
    monkeypatch.setattr("bot.router.safe_edit", edit)
    router = Router.__new__(Router)
    router.logger = MagicMock()
    error = VisionError(VisionErrorType.CONTENT_FILTERED, "blocked by policy 7", "The provider refused this prompt.")
    card = SimpleNamespace(author=SimpleNamespace(display_name="the bot"))
    asked = SimpleNamespace(author=SimpleNamespace(display_name="Mia"))

    await router._handle_vision_failure(_job(error=error), card, asked)

    embed = edit.await_args.kwargs["embed"]
    assert [(f.name, f.value) for f in embed.fields] == [("Reason", "The provider refused this prompt.")]
    assert "Mia" in embed.footer.text


@pytest.mark.parametrize(
    ("provider", "cost", "shown"),
    [(VisionProvider.CLOUDFLARE, Money.zero(), "Free"), (VisionProvider.NOVITA, Money("0.0148"), "$0.015"), (VisionProvider.NOVITA, None, "N/A")],
)
def test_the_finished_card_shows_the_cost(provider, cost, shown) -> None:
    response = VisionResponse(success=True, job_id="1", provider=provider, model_used="flux", actual_cost=cost)
    embed = Router._build_vision_status_embed(MagicMock(), "COMPLETED", _job(), SimpleNamespace(display_name="Mia"), "a ferry", response)
    assert {f.name: f.value for f in embed.fields}["Cost"] == shown
    assert "Model: flux" in embed.footer.text
