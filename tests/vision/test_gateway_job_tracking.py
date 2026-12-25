"""Finished, failed and cancelled picture jobs. Providers are faked, nothing goes over the network."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest

from bot.vision.gateway import VisionGateway
from bot.vision.types import VisionError, VisionErrorType, VisionRequest, VisionTask
from bot.vision.unified_adapter import UnifiedJobStatus, UnifiedStatus

JOB = "together:job_9"
REQUEST = VisionRequest(user_id="1", guild_id="2", task=VisionTask.TEXT_TO_IMAGE, prompt="a red car")


@pytest.fixture
def gateway(tmp_path):
    gateway = VisionGateway({"VISION_ENABLED": True, "VISION_API_KEY": "k", "VISION_ALLOWED_PROVIDERS": ["together"], "VISION_ARTIFACTS_DIR": tmp_path})

    async def submit(request):
        gateway.active_jobs[JOB] = {"request": request, "start_time": asyncio.get_running_loop().time()}
        return JOB

    with patch.object(gateway, "submit_job", submit):
        yield gateway


async def test_a_failed_download_keeps_the_providers_reason(gateway) -> None:
    """The reason used to be lost to a TypeError while the error was being built. [REH]"""
    reason = VisionError(error_type=VisionErrorType.PROVIDER_ERROR, message="410", user_message="The provider already deleted this image.")
    gateway.adapter.providers["together"] = Mock(fetch_result=AsyncMock(side_effect=reason))
    gateway.adapter.poll = AsyncMock(return_value=UnifiedJobStatus(status=UnifiedStatus.COMPLETED, progress_percentage=100))

    with pytest.raises(VisionError) as caught:
        await gateway.generate(REQUEST)

    assert caught.value is reason
    assert gateway.active_jobs == {}


async def test_a_dropped_connection_becomes_a_readable_error(gateway) -> None:
    gateway.adapter.providers["together"] = Mock(fetch_result=AsyncMock(side_effect=ConnectionError("reset")))
    gateway.adapter.poll = AsyncMock(return_value=UnifiedJobStatus(status=UnifiedStatus.COMPLETED, progress_percentage=100))

    with pytest.raises(VisionError) as caught:
        await gateway.generate(REQUEST)

    assert "could not be downloaded" in caught.value.user_message


async def test_a_cancelled_job_is_not_tracked_forever(gateway) -> None:
    gateway.adapter.poll = AsyncMock(return_value=UnifiedJobStatus(status=UnifiedStatus.RUNNING, progress_percentage=10))
    task = asyncio.create_task(gateway.generate(REQUEST))
    await asyncio.sleep(0.05)
    assert gateway.active_jobs

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert gateway.active_jobs == {}
