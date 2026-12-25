"""Free picture providers: Cloudflare Workers AI and Hugging Face Spaces. [CA][REH]

Both run the whole job inside ``submit`` (like OpenRouterPlugin), so a quota
or outage error raises there and the adapter falls through to the next
provider -- an async job that failed later in ``poll`` could not fall through.

- ``cloudflare``: ``@cf/black-forest-labs/flux-2-klein-4b`` (FLUX.2 klein). Free
  Cloudflare account: 10,000 neurons/day (~80 1024px edits), reset 00:00 UTC; on
  the free plan an empty allocation fails instead of charging. Needs
  CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN (Workers AI permission).
- ``hfspace``: public gradio Spaces on Hugging Face's shared ZeroGPU: one edits
  (default FLUX.1-Kontext-dev), one makes pictures from words (FLUX.1-schnell).
  No key: 2 GPU minutes per 24 hours, 5 with HF_TOKEN. Queues and outages happen,
  so it is the fallback, not the primary.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import time
from typing import Any

from bot.utils import picture
from bot.utils.logging import get_logger

from .types import VisionError, VisionErrorType, VisionTask
from .unified_adapter import HF_PICTURE_SPACE, NormalizedRequest, ProviderPlugin, UnifiedJobStatus, UnifiedResult, UnifiedStatus

logger = get_logger(__name__)

CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4"
CLOUDFLARE_DEFAULT_MODELS = ("@cf/black-forest-labs/flux-2-klein-9b", "@cf/black-forest-labs/flux-2-klein-4b")
# Live A/B (2026-10-23, same photo + prompt): klein-9b cleanest and fastest (2.9s)
# but ~1,400 neurons/edit (~7/day free); klein-4b ~125 (~80/day) with flatter
# colour edits. All models share one daily pool, so 9b first, 4b after. [PA]
_CF_FALLTHROUGH_ERRORS = frozenset(
    {
        VisionErrorType.QUOTA_EXCEEDED,
        VisionErrorType.RATE_LIMITED,
        VisionErrorType.SERVER_ERROR,
        VisionErrorType.CONNECTION_ERROR,
        VisionErrorType.PROVIDER_ERROR,
    }
)
CLOUDFLARE_INPUT_MAX_SIDE = 511  # docs: "All input images must be smaller than 512x512"
CLOUDFLARE_MIN_SIDE, CLOUDFLARE_MAX_SIDE = 256, 1920
OUTPUT_LONG_SIDE = 1024
# JPEG, not PNG: 8x faster to encode on the NAS CPU and ~7x smaller to upload, with the same edit
# quality (measured 2026-10-23). [PA]
INPUT_JPEG_QUALITY = 90
HF_DEFAULT_SPACE = "black-forest-labs/FLUX.1-Kontext-dev"
HF_DEFAULT_TIMEOUT_S = 120.0
HF_INPUT_MAX_SIDE = 1024
HF_KONTEXT_GUIDANCE = 2.5
HF_KONTEXT_STEPS = 28
HF_PICTURE_STEPS = 4
HF_PICTURE_SIDE_STEP = 32  # the Space's size sliders move in steps of 32
_ERROR_SNIPPET_CHARS = 300
_CF_QUOTA_MARKERS = ("4006", "daily free allocation", "neurons")
_CF_FILTER_MARKERS = ("nsfw", "flagged", "safety", "moderat")
_HF_QUOTA_MARKERS = ("quota", "gpu task aborted", "exceeded your")
_HF_BLOCKED_MARKER = "blocked by our content filter"  # "the content filter is busy" is a fault, not a refusal
# A "successful" edit can come back visibly identical (2026-10-24: Kontext-dev,
# "make the vial say estrogen": label unchanged). Compared on a blurred 128px
# greyscale grid: that no-op peaked at 11.1 per 16px cell / 0.31% pixels moved;
# a real (bandana) edit at 39.3 / 8.4%. Unchanged = both below these. [REH]
UNCHANGED_GRID = 128
UNCHANGED_CELL = 16
UNCHANGED_MAX_CELL = 18.0
UNCHANGED_MAX_SHARE = 0.01
UNCHANGED_PIXEL_DELTA = 30
FIRMER_EDIT_SUFFIX = ". Make this change clearly and visibly; keep everything else the same."
UNCHANGED_USER_MESSAGE = "The free editor sent the picture back unchanged. Try wording it more directly (e.g. replace the text X with Y)."


def _snippet(text: str) -> str:
    return " ".join(str(text or "").split())[:_ERROR_SNIPPET_CHARS]


def _round16(value: float) -> int:
    return max(16, int(round(value / 16.0)) * 16)


def output_dims(width: int, height: int, long_side: int = OUTPUT_LONG_SIDE) -> tuple[int, int]:
    """Keep the source aspect ratio; long side ``long_side``; multiples of 16 within Cloudflare's 256-1920."""
    width, height = max(1, int(width)), max(1, int(height))
    scale = long_side / max(width, height)
    w = min(CLOUDFLARE_MAX_SIDE, max(CLOUDFLARE_MIN_SIDE, _round16(width * scale)))
    h = min(CLOUDFLARE_MAX_SIDE, max(CLOUDFLARE_MIN_SIDE, _round16(height * scale)))
    return w, h


def _edit_metrics(before: bytes, after: bytes) -> tuple[float, float]:
    """(max 16px-cell mean difference, share of pixels moved) on a blurred 128px grid."""
    from PIL import Image, ImageChops, ImageFilter  # lazy: heavy import

    side, cell = UNCHANGED_GRID, UNCHANGED_CELL

    def _norm(data: bytes) -> Any:
        with Image.open(io.BytesIO(data)) as img:
            return img.convert("L").resize((side, side)).filter(ImageFilter.GaussianBlur(1.5))

    diff = ImageChops.difference(_norm(before), _norm(after))
    hist = diff.histogram()
    share = sum(hist[UNCHANGED_PIXEL_DELTA + 1 :]) / (side * side)
    cells = []
    for y in range(0, side, cell):
        for x in range(0, side, cell):
            block = diff.crop((x, y, x + cell, y + cell)).histogram()
            cells.append(sum(i * n for i, n in enumerate(block)) / (cell * cell))
    return max(cells), share


async def edit_is_unchanged(before: bytes | None, after: bytes) -> bool:
    """True when ``after`` is visibly the same picture as ``before`` (off the event loop)."""
    if not before or not after:
        return False
    try:
        max_cell, share = await asyncio.to_thread(_edit_metrics, before, after)
    except Exception as exc:  # noqa: BLE001 - undecodable output: let the normal path handle it
        logger.debug(f"edit.unchanged_check_failed error={exc}")
        return False
    unchanged = max_cell < UNCHANGED_MAX_CELL and share < UNCHANGED_MAX_SHARE
    logger.info(f"edit.change_check max_cell={max_cell:.1f} share={share:.2%} unchanged={unchanged}")
    return unchanged


def _unchanged_error(provider: str) -> VisionError:
    return VisionError(message=f"{provider} returned the image unchanged", error_type=VisionErrorType.PROVIDER_ERROR, user_message=UNCHANGED_USER_MESSAGE)


async def prepare_input_image(request: NormalizedRequest, max_side: int) -> tuple[bytes, int, int]:
    """Source image as JPEG within ``max_side`` (off the event loop). [PA][IV]"""
    data = request.input_image_data
    if not data:
        raise VisionError(
            message="image edit needs input_image_data",
            error_type=VisionErrorType.VALIDATION_ERROR,
            user_message="I need an image to edit.",
        )
    try:
        return await asyncio.to_thread(picture.for_edit, data, max_side, INPUT_JPEG_QUALITY)
    except Exception as exc:  # noqa: BLE001 - any decode failure is a bad input
        raise VisionError(
            message=f"could not decode input image: {exc}",
            error_type=VisionErrorType.VALIDATION_ERROR,
            user_message="I couldn't read that image. Try a PNG, JPG or WebP.",
        ) from exc


def _seed_fields(seed: Any) -> list[Any]:
    """[seed, pick one at random], as the Spaces want it."""
    return [int(seed or 0), seed is None]


def _data_url(png_or_b64: bytes | str, mime: str = "image/png") -> str:
    b64 = png_or_b64 if isinstance(png_or_b64, str) else base64.b64encode(png_or_b64).decode()
    return f"data:{mime};base64,{b64}"


class _InlineResultPlugin(ProviderPlugin):
    """Shared poll/fetch for providers that finish inside ``submit``."""

    # Both allowances come back by themselves, and a refusal takes 0.3 to 1 s against 30 s for a
    # slower stand-in. Cloudflare: refused at 16:54, making pictures again by 20:40 (2026-12-25).
    rests_when_empty = False

    def __init__(self, name: str, config: dict[str, Any], api_key: str) -> None:
        super().__init__(name, config, api_key)
        self._results: dict[str, dict[str, Any]] = {}

    def _store(self, assets: list[str], model: str) -> str:
        job_id = f"{self.name}_{int(time.time() * 1000)}"
        self._results[job_id] = {"assets": assets, "model": model}
        return job_id

    async def poll(self, job_id: str) -> UnifiedJobStatus:
        if job_id not in self._results:
            return UnifiedJobStatus(status=UnifiedStatus.FAILED, progress_percentage=0, phase="Job not found")
        return UnifiedJobStatus(status=UnifiedStatus.COMPLETED, progress_percentage=100, phase="Picture ready", actual_cost=0.0)

    async def fetch_result(self, job_id: str) -> UnifiedResult:
        job = self._results.pop(job_id, {})
        return UnifiedResult(assets=list(job.get("assets") or []), final_cost=0.0, provider_used=self.name, metadata={"model": job.get("model", "unknown")})

    def _unsupported(self, request: NormalizedRequest) -> VisionError:
        return VisionError(
            message=f"{self.name} does not support task {request.task}",
            error_type=VisionErrorType.UNSUPPORTED_TASK,
            user_message=f"{self.name} only makes and edits pictures.",
        )


class CloudflareWorkersAIPlugin(_InlineResultPlugin):
    """Cloudflare Workers AI FLUX.2 klein: image edits (``input_image_0``) and generation.

    Both tasks share the model ladder and the one 10k-neuron daily pool.
    """

    def __init__(self, name: str, config: dict[str, Any], api_key: str) -> None:
        super().__init__(name, config, api_key)
        self.base_url = str(config.get("base_url") or CLOUDFLARE_API_BASE).rstrip("/")
        self.model_map = {VisionTask.IMAGE_TO_IMAGE: self.model, VisionTask.TEXT_TO_IMAGE: self.model}

    @property
    def models(self) -> list[str]:
        """Ordered model ladder (CLOUDFLARE_IMAGE_EDIT_MODEL, comma-separated)."""
        raw = self.config.get("model") or ",".join(CLOUDFLARE_DEFAULT_MODELS)
        parts = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
        return [m.strip() for m in parts if str(m).strip()] or list(CLOUDFLARE_DEFAULT_MODELS)

    @property
    def model(self) -> str:
        return self.models[0]

    @property
    def account_id(self) -> str:
        return str(self.config.get("account_id") or "").strip()

    def capabilities(self) -> dict[str, Any]:
        return {
            "modes": [VisionTask.IMAGE_TO_IMAGE, VisionTask.TEXT_TO_IMAGE],
            "max_size": (CLOUDFLARE_MAX_SIDE, CLOUDFLARE_MAX_SIDE),
            "max_steps": 4,
            "supports_negative_prompt": False,
            "supports_batch": False,
            "nsfw_policy": "filtered",
        }

    def _form(self, request: NormalizedRequest, png: bytes | None, orig_w: int, orig_h: int):
        import aiohttp

        if png is None:  # generation: honour the requested size within Cloudflare's range
            width, height = output_dims(orig_w, orig_h, long_side=min(CLOUDFLARE_MAX_SIDE, max(CLOUDFLARE_MIN_SIDE, orig_w, orig_h)))
        else:
            width, height = output_dims(orig_w, orig_h)
        form = aiohttp.FormData()  # same fields for klein-4b/9b and flux-2-dev
        form.add_field("prompt", request.prompt)
        if png is not None:
            form.add_field("input_image_0", png, filename="input.jpg", content_type="image/jpeg")
        form.add_field("width", str(width))
        form.add_field("height", str(height))
        if request.seed is not None:
            form.add_field("seed", str(int(request.seed)))
        return form

    async def submit(self, request: NormalizedRequest) -> str:
        if request.task not in (VisionTask.IMAGE_TO_IMAGE, VisionTask.TEXT_TO_IMAGE):
            raise self._unsupported(request)
        if not self.account_id or not self.api_key:
            raise VisionError(
                message="cloudflare needs CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN",
                error_type=VisionErrorType.AUTHENTICATION_ERROR,
                user_message="Cloudflare image editing is not configured.",
            )
        if request.task == VisionTask.IMAGE_TO_IMAGE:
            png, orig_w, orig_h = await prepare_input_image(request, CLOUDFLARE_INPUT_MAX_SIDE)
        else:
            png, orig_w, orig_h = None, int(request.width or 1024), int(request.height or 1024)
        await self.startup()
        # A "@cf/" preferred model is one rung of VISION_IMAGE_FALLBACK_MODELS: only that one.
        preferred = request.preferred_model or ""
        models = [preferred] if preferred.startswith("@cf/") else self.models
        last_error: VisionError | None = None
        for model in models:
            try:
                image = await self._run_model(model, request, png, orig_w, orig_h)
                if request.task == VisionTask.IMAGE_TO_IMAGE and await edit_is_unchanged(png, base64.b64decode(image)):
                    raise _unchanged_error(f"cloudflare {model}")
            except VisionError as exc:
                if exc.error_type not in _CF_FALLTHROUGH_ERRORS:
                    raise
                logger.warning(f"cloudflare.model_failed model={model} error_type={exc.error_type.value} trying_next={model != models[-1]}")
                last_error = exc
                continue
            return self._store([_data_url(image)], model)
        raise last_error  # type: ignore[misc] - loop ran at least once

    async def _run_model(self, model: str, request: NormalizedRequest, png: bytes | None, orig_w: int, orig_h: int) -> str:
        url = f"{self.base_url}/accounts/{self.account_id}/ai/run/{model}"
        try:
            async with self.session.post(url, data=self._form(request, png, orig_w, orig_h), headers={"Authorization": f"Bearer {self.api_key}"}) as response:
                text = await response.text()
                self._raise_for_status(response.status, text)
        except VisionError:
            raise
        except Exception as exc:  # noqa: BLE001 - network/timeout -> retryable connection error
            raise VisionError(
                message=f"cloudflare connection error: {exc!s}",
                error_type=VisionErrorType.CONNECTION_ERROR,
                user_message="Couldn't reach Cloudflare. Please try again.",
            ) from exc
        return self._extract_image(text)

    @staticmethod
    def _extract_image(text: str) -> str:
        try:
            data = json.loads(text)
        except ValueError:
            data = {}
        result = data.get("result") if isinstance(data, dict) else None
        image = result.get("image") if isinstance(result, dict) else None
        if not isinstance(image, str) or not image:
            raise VisionError(
                message=f"cloudflare returned no image: {_snippet(text)}",
                error_type=VisionErrorType.PROVIDER_ERROR,
                user_message="Cloudflare returned no image.",
            )
        return image

    def _raise_for_status(self, status: int, text: str) -> None:
        if status == 200:
            return
        lowered = (text or "").lower()
        detail = f"cloudflare {status}: {_snippet(text)}"
        if any(marker in lowered for marker in _CF_QUOTA_MARKERS) or status == 402:
            raise VisionError(message=detail, error_type=VisionErrorType.QUOTA_EXCEEDED, user_message="The free Cloudflare picture allowance is used up for now. It is back by 00:00 UTC at the latest.")
        if status in (401, 403):
            raise VisionError(message=detail, error_type=VisionErrorType.AUTHENTICATION_ERROR, user_message="Cloudflare rejected the API token. Check CLOUDFLARE_API_TOKEN (needs Workers AI).")
        if status == 429:
            raise VisionError(message=detail, error_type=VisionErrorType.RATE_LIMITED, user_message="Cloudflare is rate limiting edits. Wait a moment.")
        if any(marker in lowered for marker in _CF_FILTER_MARKERS):
            raise VisionError(message=detail, error_type=VisionErrorType.CONTENT_FILTERED, user_message="Cloudflare's safety filter blocked that one.")
        if status >= 500:
            raise VisionError(message=detail, error_type=VisionErrorType.SERVER_ERROR, user_message="Cloudflare is having trouble. Please try again.")
        raise VisionError(message=detail, error_type=VisionErrorType.VALIDATION_ERROR, user_message="Cloudflare rejected that request.")


def space_base_url(space: str) -> str:
    """``owner/Name.x`` -> ``https://owner-name-x.hf.space`` (Hugging Face's subdomain rule)."""
    slug = re.sub(r"[^a-z0-9]+", "-", space.strip().lower()).strip("-")
    return f"https://{slug}.hf.space"


class HuggingFaceSpacePlugin(_InlineResultPlugin):
    """Pictures through public gradio Spaces' REST API: (upload ->) call -> SSE -> download."""

    def __init__(self, name: str, config: dict[str, Any], api_key: str) -> None:
        super().__init__(name, config, api_key)
        self.model_map = {VisionTask.IMAGE_TO_IMAGE: self.space, VisionTask.TEXT_TO_IMAGE: HF_PICTURE_SPACE}

    @property
    def space(self) -> str:
        """The Space that edits; it must take FLUX.1 Kontext's inputs."""
        return str(self.config.get("space") or HF_DEFAULT_SPACE)

    def session_timeout_s(self) -> float:
        """Shared GPU queues: allow the whole run, not VISION_PROVIDER_TIMEOUT_MS. [REH]"""
        try:
            return max(30.0, float(self.config.get("timeout_s") or HF_DEFAULT_TIMEOUT_S))
        except (TypeError, ValueError):
            return HF_DEFAULT_TIMEOUT_S

    def capabilities(self) -> dict[str, Any]:
        return {
            "modes": [VisionTask.IMAGE_TO_IMAGE, VisionTask.TEXT_TO_IMAGE],
            "max_size": (2048, 2048),
            "max_steps": HF_KONTEXT_STEPS,
            "supports_negative_prompt": False,
            "supports_batch": False,
            "nsfw_policy": "provider",
        }

    def _headers(self) -> dict[str, str]:
        token = str(self.api_key or "").strip()
        return {"Authorization": f"Bearer {token}"} if token.startswith("hf_") else {}

    async def submit(self, request: NormalizedRequest) -> str:
        if request.task == VisionTask.IMAGE_TO_IMAGE:
            space, (png, _, _) = self.space, await prepare_input_image(request, HF_INPUT_MAX_SIDE)
            work = self._edit(space, png, request)
        elif request.task == VisionTask.TEXT_TO_IMAGE:
            space, work = HF_PICTURE_SPACE, self._make(HF_PICTURE_SPACE, request)
        else:
            raise self._unsupported(request)
        try:
            mime, data = await work
        except VisionError:
            raise
        except Exception as exc:  # noqa: BLE001 - network/timeout/bad JSON
            raise VisionError(
                message=f"hfspace {space} error: {exc!s}",
                error_type=VisionErrorType.CONNECTION_ERROR,
                user_message="The free Hugging Face service didn't answer. Please try again.",
            ) from exc
        return self._store([_data_url(data, mime)], space)

    async def _make(self, space: str, request: NormalizedRequest) -> tuple[str, bytes]:
        """A picture from words alone."""
        await self.startup()
        size = [side // HF_PICTURE_SIDE_STEP * HF_PICTURE_SIDE_STEP for side in output_dims(request.width or 1024, request.height or 1024)]
        return await self._run(space, [request.prompt, *_seed_fields(request.seed), *size, HF_PICTURE_STEPS])

    async def _edit(self, space: str, png: bytes, request: NormalizedRequest) -> tuple[str, bytes]:
        """The picture edited; asked once more, firmer, when it comes back unchanged."""
        await self.startup()
        image = {"path": await self._upload(space, png), "meta": {"_type": "gradio.FileData"}}
        settings = [HF_KONTEXT_GUIDANCE, HF_KONTEXT_STEPS]
        mime, data = await self._run(space, [image, request.prompt, *_seed_fields(request.seed), *settings])
        if await edit_is_unchanged(png, data):
            logger.warning(f"hfspace.unchanged space={space} retrying_firmer=True")
            mime, data = await self._run(space, [image, request.prompt.rstrip(" .") + FIRMER_EDIT_SUFFIX, *_seed_fields(None), *settings])
            if await edit_is_unchanged(png, data):
                raise _unchanged_error(f"hfspace {space}")
        return mime, data

    async def _upload(self, space: str, png: bytes) -> str:
        import aiohttp

        form = aiohttp.FormData()
        form.add_field("files", png, filename="input.jpg", content_type="image/jpeg")
        async with self.session.post(f"{space_base_url(space)}/gradio_api/upload", data=form, headers=self._headers()) as response:
            text = await response.text()
            self._check_http(space, response.status, text, "upload")
        return json.loads(text)[0]

    async def _run(self, space: str, inputs: list[Any]) -> tuple[str, bytes]:
        """Start the Space's ``infer`` with ``inputs``, wait for the picture and fetch it."""
        api = f"{space_base_url(space)}/gradio_api"
        async with self.session.post(f"{api}/call/infer", json={"data": inputs}, headers=self._headers()) as response:
            text = await response.text()
            self._check_http(space, response.status, text, "call")
        return await self._download(space, await self._await_result(space, f"{api}/queue/data?session_hash={json.loads(text)['event_id']}"))

    async def _await_result(self, space: str, stream_url: str) -> str:
        """Follow the job to its end in the Space's queue. The stream made for this, call/infer/<id>,
        says "null" for every failure; the queue says why: quota, filter, bad input. [REH]"""
        async with self.session.get(stream_url, headers=self._headers()) as response:
            self._check_http(space, response.status, "", "result")
            async for raw in response.content:
                line = raw.decode("utf-8", "replace").strip()
                news = json.loads(line[len("data:") :]) if line.startswith("data:") else {}
                output = news.get("output") or {}
                if news.get("msg") == "process_completed" and news.get("success"):
                    return self._result_url(space, output.get("data"))
                if news.get("msg") in ("process_completed", "unexpected_error"):
                    self._raise_space_error(space, json.dumps(output or news.get("message")))
        raise VisionError(message=f"hfspace {space} stream ended without a result", error_type=VisionErrorType.PROVIDER_ERROR, user_message="The free Hugging Face service returned nothing.")

    @staticmethod
    def _result_url(space: str, data: Any) -> str:
        first = data[0] if isinstance(data, list) and data else None
        url = first.get("url") if isinstance(first, dict) else None
        if not str(url or "").startswith("https://"):
            raise VisionError(message=f"hfspace {space} bad result: {_snippet(json.dumps(data))}", error_type=VisionErrorType.PROVIDER_ERROR, user_message="The free Hugging Face service returned nothing.")
        return str(url)

    async def _download(self, space: str, url: str) -> tuple[str, bytes]:
        async with self.session.get(url, headers=self._headers()) as response:
            self._check_http(space, response.status, "", "download")
            mime = (response.headers.get("Content-Type") or "image/webp").split(";")[0].strip()
            return (mime if mime.startswith("image/") else "image/webp"), await response.read()

    @staticmethod
    def _raise_space_error(space: str, payload: str) -> None:
        lowered = payload.lower()
        detail = f"hfspace {space} error: {_snippet(payload)}"
        if any(marker in lowered for marker in _HF_QUOTA_MARKERS):
            raise VisionError(message=detail, error_type=VisionErrorType.QUOTA_EXCEEDED, user_message="The free Hugging Face GPU quota is used up for now.")
        if _HF_BLOCKED_MARKER in lowered:
            raise VisionError(message=detail, error_type=VisionErrorType.CONTENT_FILTERED, user_message="The free Hugging Face service's content filter blocked that one.")
        raise VisionError(message=detail, error_type=VisionErrorType.PROVIDER_ERROR, user_message="The free Hugging Face service failed on that one.")

    @staticmethod
    def _check_http(space: str, status: int, text: str, stage: str) -> None:
        if status == 200:
            return
        detail = f"hfspace {space} {stage} {status}: {_snippet(text)}"
        if status == 429:
            raise VisionError(message=detail, error_type=VisionErrorType.RATE_LIMITED, user_message="The free Hugging Face service is busy. Wait a moment.")
        if status in (401, 403):
            raise VisionError(message=detail, error_type=VisionErrorType.AUTHENTICATION_ERROR, user_message="Hugging Face rejected the request. Check HF_TOKEN.")
        error_type = VisionErrorType.SERVER_ERROR if status >= 500 else VisionErrorType.PROVIDER_ERROR
        raise VisionError(message=detail, error_type=error_type, user_message="The free Hugging Face service is unavailable right now.")
