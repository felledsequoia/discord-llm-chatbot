"""NvidiaPlugin's IMAGE_TO_IMAGE support (FLUX.1 Kontext [dev]) was tried and
reverted: a live request to NVIDIA's hosted GenAI endpoint
(ai.api.nvidia.com/v1/genai/black-forest-labs/flux.1-kontext-dev) came back
422 `{"detail":"Expected: example_id, got: base64"}` - this hosted tier only
accepts one of NVIDIA's 3 canned demo images, not an arbitrary user-uploaded
photo. NVIDIA does ship a real self-hostable NIM microservice for Kontext
editing, but that's a different deployment (your own GPU/endpoint), not this
public API. These tests guard against silently re-introducing IMAGE_TO_IMAGE
here without first confirming a genai_base_url that actually accepts
uploaded images. [CMV][REH]
"""

import pytest

from bot.vision.types import VisionErrorType, VisionTask
from bot.vision.unified_adapter import NormalizedRequest, NvidiaPlugin, VisionError


def test_nvidia_only_advertises_text_to_image() -> None:
    plugin = NvidiaPlugin("nvidia", {}, "test-nvidia-key-0123456789")
    modes = plugin.capabilities()["modes"]
    assert modes == [VisionTask.TEXT_TO_IMAGE]
    assert VisionTask.IMAGE_TO_IMAGE not in modes


def test_nvidia_model_map_has_no_image_to_image_entry() -> None:
    plugin = NvidiaPlugin("nvidia", {}, "test-nvidia-key-0123456789")
    assert VisionTask.IMAGE_TO_IMAGE not in plugin.model_map
    assert plugin.model_map[VisionTask.TEXT_TO_IMAGE] == "black-forest-labs/flux.2-klein-4b"


@pytest.mark.asyncio
async def test_image_to_image_request_rejected_before_any_network_call() -> None:
    """submit() must reject IMAGE_TO_IMAGE immediately (UNSUPPORTED_TASK) -
    never attempt an HTTP call the provider is known to reject."""
    plugin = NvidiaPlugin("nvidia", {}, "test-nvidia-key-0123456789")
    request = NormalizedRequest(
        task=VisionTask.IMAGE_TO_IMAGE,
        prompt="give this man a beard",
        input_image_data=b"fake-source-image-bytes",
    )

    try:
        with pytest.raises(VisionError) as excinfo:
            await plugin.submit(request)
        assert excinfo.value.error_type == VisionErrorType.UNSUPPORTED_TASK
    finally:
        await plugin.shutdown()


class _Answer:
    status = 200

    def __init__(self, artifacts: list[dict]) -> None:
        self.artifacts = artifacts

    async def json(self) -> dict:
        return {"artifacts": self.artifacts}

    async def text(self) -> str:
        return ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self, artifacts: list[dict]) -> None:
        self.artifacts, self.sent = artifacts, []

    def post(self, _url, json, headers):
        self.sent.append(json)
        return _Answer(self.artifacts)


@pytest.mark.asyncio
async def test_a_black_square_is_not_a_picture() -> None:
    """NVIDIA answers 200 with a black JPEG marked CONTENT_FILTERED; users would get that square."""
    plugin = NvidiaPlugin("nvidia", {}, "k")
    plugin.session = _Session([{"base64": "AAAA", "finishReason": "CONTENT_FILTERED"}])
    with pytest.raises(VisionError) as err:
        await plugin.submit(NormalizedRequest(task=VisionTask.TEXT_TO_IMAGE, prompt="a bowl of oranges"))
    assert err.value.error_type == VisionErrorType.PROVIDER_ERROR and "black square" in err.value.message


@pytest.mark.asyncio
async def test_no_seed_is_sent() -> None:
    """flux.2-klein-4b refuses the whole request (422) when it carries one."""
    plugin = NvidiaPlugin("nvidia", {}, "k")
    plugin.session = _Session([{"base64": "AAAA", "finishReason": "SUCCESS"}])
    assert await plugin.submit(NormalizedRequest(task=VisionTask.TEXT_TO_IMAGE, prompt="a bowl of oranges", seed=5))
    assert plugin.session.sent == [{"prompt": "a bowl of oranges"}]
