"""Free image providers must not eat the user's image budget. [CMV][REH]"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from bot.vision.money import Money
from bot.vision.orchestrator import VisionOrchestrator
from bot.vision.types import VisionJob, VisionJobState, VisionProvider, VisionRequest, VisionResponse, VisionTask

ESTIMATE = Money("0.0148")


async def _booked_cost(tmp_path, provider: VisionProvider, reported: Money) -> Money:
    """Run one finished job through the orchestrator; return what the budget was charged."""
    config = {
        "VISION_MAX_CONCURRENT_JOBS": 1,
        "VISION_MAX_USER_CONCURRENT_JOBS": 1,
        "VISION_ARTIFACTS_DIR": str(tmp_path),
        "VISION_JOBS_DIR": str(tmp_path),
        "VISION_LEDGER_PATH": str(tmp_path / "ledger.json"),
        "VISION_POLICY_PATH": str(tmp_path / "policy.json"),
    }
    with patch("bot.vision.orchestrator.VisionJobStore", return_value=AsyncMock()):
        orchestrator = VisionOrchestrator(config)
    orchestrator.gateway = AsyncMock()
    orchestrator.budget_manager = AsyncMock()
    orchestrator.gateway.generate.return_value = VisionResponse(success=True, job_id="job-1", provider=provider, model_used="m", actual_cost=reported)
    request = VisionRequest(task=VisionTask.IMAGE_TO_IMAGE, prompt="add a hat", user_id="42", input_image_data=b"png")
    request.estimated_cost = ESTIMATE
    job = VisionJob(job_id="job-1", request=request, state=VisionJobState.QUEUED)

    await orchestrator._execute_job(job)

    assert job.state is VisionJobState.COMPLETED
    booking = orchestrator.budget_manager.finalize_reservation.await_args.kwargs
    assert booking["reserved_amount"] == ESTIMATE  # the hold is released in full either way
    return booking["actual_cost"]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [VisionProvider.CLOUDFLARE, VisionProvider.HFSPACE])
async def test_free_edit_costs_the_user_nothing(tmp_path, provider) -> None:
    assert (await _booked_cost(tmp_path, provider, Money.zero())).is_zero()


@pytest.mark.asyncio
async def test_paid_job_that_reports_no_cost_is_still_charged(tmp_path) -> None:
    assert await _booked_cost(tmp_path, VisionProvider.NOVITA, Money.zero()) == Money("0.02")


@pytest.mark.asyncio
async def test_paid_job_is_charged_what_it_reports(tmp_path) -> None:
    assert await _booked_cost(tmp_path, VisionProvider.NOVITA, Money("0.0060")) == Money("0.0060")
