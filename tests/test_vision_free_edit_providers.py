"""Free picture providers: Cloudflare Workers AI + Hugging Face Spaces [CA][REH][SFT]."""

from __future__ import annotations

import asyncio
import base64
import io
import json

import pytest
from PIL import Image

from bot.utils import picture
from bot.vision import free_edit_providers as fep
from bot.vision.free_edit_providers import (
    CloudflareWorkersAIPlugin,
    HuggingFaceSpacePlugin,
    output_dims,
    space_base_url,
)
from bot.vision.types import VisionError, VisionErrorType, VisionRequest, VisionTask
from bot.vision.unified_adapter import HF_PICTURE_SPACE, HFSPACE_ANONYMOUS_KEY, NormalizedRequest, UnifiedStatus, UnifiedVisionAdapter


def _png(w=800, h=600) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "red").save(buf, "PNG")
    return buf.getvalue()


def _request(**kw) -> NormalizedRequest:
    base = dict(task=VisionTask.IMAGE_TO_IMAGE, prompt="make it blue", input_image_data=_png(), seed=None)
    base.update(kw)
    return NormalizedRequest(**base)


class _Resp:
    def __init__(self, status=200, text="", body=b"", lines=(), headers=None):
        self.status, self._text, self._body = status, text, body
        self.headers = headers or {}
        self.content = self._lines(lines)

    @staticmethod
    async def _gen(lines):
        for line in lines:
            yield line.encode()

    def _lines(self, lines):
        return self._gen(lines)

    async def text(self):
        return self._text

    async def read(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def _next(self, method, url, kw):
        self.calls.append((method, url, kw))
        return self.responses.pop(0)

    def post(self, url, **kw):
        return self._next("POST", url, kw)

    def get(self, url, **kw):
        return self._next("GET", url, kw)


def _cf(session, models="@cf/black-forest-labs/flux-2-klein-4b") -> CloudflareWorkersAIPlugin:
    plugin = CloudflareWorkersAIPlugin("cloudflare", {"account_id": "acct123", "model": models}, "cf-token-abcdefghij")
    plugin.session = session
    return plugin


def _form_fields(form) -> dict:
    return {f[0]["name"]: f[2] for f in form._fields}


# -- helpers ---------------------------------------------------------------


def test_output_dims_keep_aspect_and_limits():
    assert output_dims(800, 600) == (1024, 768)
    assert output_dims(600, 800) == (768, 1024)
    assert output_dims(4000, 100) == (1024, 256)  # min side clamp
    w, h = output_dims(1000, 999)
    assert w % 16 == 0 and h % 16 == 0


def test_space_base_url():
    assert space_base_url("black-forest-labs/FLUX.1-Kontext-dev") == "https://black-forest-labs-flux-1-kontext-dev.hf.space"


# -- cloudflare ---------------------------------------------------------------


async def test_cloudflare_edit_sends_small_input_and_returns_data_url():
    session = _Session([_Resp(200, json.dumps({"result": {"image": "QUJD"}, "success": True}))])
    plugin = _cf(session)
    job = await plugin.submit(_request(seed=7))
    method, url, kw = session.calls[0]
    assert url.endswith("/accounts/acct123/ai/run/@cf/black-forest-labs/flux-2-klein-4b")
    assert kw["headers"]["Authorization"] == "Bearer cf-token-abcdefghij"
    fields = _form_fields(kw["data"])
    assert fields["prompt"] == "make it blue" and fields["width"] == "1024" and fields["height"] == "768" and fields["seed"] == "7"
    with Image.open(io.BytesIO(fields["input_image_0"])) as sent:
        assert max(sent.size) < 512  # Cloudflare: inputs must be smaller than 512x512
        assert sent.format == "JPEG"
    assert (await plugin.poll(job)).status == UnifiedStatus.COMPLETED
    assert (await plugin.fetch_result(job)).assets == ["data:image/png;base64,QUJD"]


@pytest.mark.parametrize(
    ("status", "text", "kind"),
    [
        (429, '{"errors":[{"code":4006,"message":"you have used up your daily free allocation of 10,000 neurons"}]}', VisionErrorType.QUOTA_EXCEEDED),
        (429, '{"errors":[{"message":"rate limited"}]}', VisionErrorType.RATE_LIMITED),
        (401, "bad token", VisionErrorType.AUTHENTICATION_ERROR),
        (400, '{"errors":[{"message":"input flagged as NSFW"}]}', VisionErrorType.CONTENT_FILTERED),
        (503, "down", VisionErrorType.SERVER_ERROR),
        (200, '{"result":{}}', VisionErrorType.PROVIDER_ERROR),
    ],
)
async def test_cloudflare_error_mapping(status, text, kind):
    with pytest.raises(VisionError) as err:
        await _cf(_Session([_Resp(status, text)])).submit(_request())
    assert err.value.error_type == kind


async def test_cloudflare_rejects_non_edit_and_bad_image():
    plugin = _cf(_Session([]))
    with pytest.raises(VisionError) as err:
        await plugin.submit(_request(task=VisionTask.VIDEO_GENERATION))
    assert err.value.error_type == VisionErrorType.UNSUPPORTED_TASK
    with pytest.raises(VisionError) as err:
        await plugin.submit(_request(input_image_data=b"not an image"))
    assert err.value.error_type == VisionErrorType.VALIDATION_ERROR


# -- hugging face space ------------------------------------------------------------


def _hf(session, key=HFSPACE_ANONYMOUS_KEY) -> HuggingFaceSpacePlugin:
    plugin = HuggingFaceSpacePlugin("hfspace", {}, key)
    plugin.session = session
    return plugin


def _finished(output: dict, success: bool = True) -> str:
    """The last line of a Space's queue."""
    return "data: " + json.dumps({"msg": "process_completed", "event_id": "ev1", "output": output, "success": success})


def _hf_ok(final_lines):
    return [
        _Resp(200, json.dumps(["/tmp/gradio/x/input.png"])),
        _Resp(200, json.dumps({"event_id": "ev1"})),
        _Resp(200, lines=final_lines),
        _Resp(200, body=b"WEBP", headers={"Content-Type": "image/webp"}),
    ]


async def test_hfspace_edit_flow_anonymous():
    url = "https://black-forest-labs-flux-1-kontext-dev.hf.space/gradio_api/file=/tmp/out.webp"
    session = _Session(_hf_ok(['data: {"msg": "estimation", "rank": 0}', "", 'data: {"msg": "process_starts"}', _finished({"data": [{"url": url}, 42]})]))
    plugin = _hf(session)
    job = await plugin.submit(_request())
    upload, call, stream, download = session.calls
    assert upload[1].endswith("/gradio_api/upload") and call[1].endswith("/gradio_api/call/infer")
    data = call[2]["json"]["data"]
    assert data[0]["path"] == "/tmp/gradio/x/input.png" and data[1] == "make it blue" and data[3] is True  # random seed
    assert stream[1].endswith("/gradio_api/queue/data?session_hash=ev1") and download[1] == url
    assert all("Authorization" not in c[2].get("headers", {}) for c in session.calls)  # placeholder key never sent
    assert (await plugin.fetch_result(job)).assets == ["data:image/webp;base64," + base64.b64encode(b"WEBP").decode()]


async def test_hfspace_sends_real_token_and_fixed_seed():
    session = _Session(_hf_ok([_finished({"data": [{"url": "https://x.hf.space/f.webp"}]})]))
    await _hf(session, key="hf_realtoken123").submit(_request(seed=5))
    assert session.calls[0][2]["headers"]["Authorization"] == "Bearer hf_realtoken123"
    data = session.calls[1][2]["json"]["data"]
    assert data[2] == 5 and data[3] is False


@pytest.mark.parametrize(
    ("last", "kind"),
    [
        (_finished({"error": "You have exceeded your free ZeroGPU quota (70s requested vs. 30s left).", "title": "ZeroGPU quota exceeded"}, False), VisionErrorType.QUOTA_EXCEEDED),
        (_finished({"error": "Space app has reached its GPU limit.", "title": "ZeroGPU quota exceeded"}, False), VisionErrorType.QUOTA_EXCEEDED),
        (_finished({"error": "This request was blocked by our content filter.", "title": "Error"}, False), VisionErrorType.CONTENT_FILTERED),
        (_finished({"error": "The content filter is busy, please retry.", "title": "Error"}, False), VisionErrorType.PROVIDER_ERROR),
        (_finished({"error": None}, False), VisionErrorType.PROVIDER_ERROR),
        (_finished({"data": []}), VisionErrorType.PROVIDER_ERROR),
        ('data: {"msg": "unexpected_error", "message": "Session not found"}', VisionErrorType.PROVIDER_ERROR),
    ],
)
async def test_hfspace_space_errors(last, kind):
    session = _Session(_hf_ok([last])[:3])
    with pytest.raises(VisionError) as err:
        await _hf(session).submit(_request())
    assert err.value.error_type == kind


async def test_hfspace_busy_and_stream_without_result():
    with pytest.raises(VisionError) as err:
        await _hf(_Session([_Resp(429, "busy")])).submit(_request())
    assert err.value.error_type == VisionErrorType.RATE_LIMITED
    with pytest.raises(VisionError) as err:
        await _hf(_Session(_hf_ok(['data: {"msg": "heartbeat"}'])[:3])).submit(_request())
    assert err.value.error_type == VisionErrorType.PROVIDER_ERROR


async def test_hfspace_makes_a_picture_from_words():
    url = "https://black-forest-labs-flux-1-schnell.hf.space/gradio_api/file=/tmp/out.webp"
    session = _Session(_hf_ok([_finished({"data": [{"url": url}, 42]})])[1:])  # nothing to upload
    plugin = _hf(session)
    job = await plugin.submit(_request(task=VisionTask.TEXT_TO_IMAGE, input_image_data=None, width=1344, height=776))
    assert [c[1].split("/gradio_api/")[1] for c in session.calls] == ["call/infer", "queue/data?session_hash=ev1", "file=/tmp/out.webp"]
    prompt, seed, random_seed, width, height, steps = session.calls[0][2]["json"]["data"]
    assert (prompt, seed, random_seed, steps) == ("make it blue", 0, True, 4)
    assert width % 32 == 0 and height % 32 == 0 and width > height  # the Space refuses other sizes
    result = await plugin.fetch_result(job)
    assert result.metadata["model"] == HF_PICTURE_SPACE and result.assets[0].startswith("data:image/webp;base64,")


def test_hfspace_timeout_ignores_short_global_timeout():
    plugin = HuggingFaceSpacePlugin("hfspace", {"timeout_ms": 45000, "timeout_s": 120}, HFSPACE_ANONYMOUS_KEY)
    assert plugin.session_timeout_s() == 120


# -- adapter wiring ---------------------------------------------------------------


def _adapter(**cfg) -> UnifiedVisionAdapter:
    base = {"VISION_ALLOWED_PROVIDERS": "cloudflare,hfspace,novita", "VISION_API_KEY": "novita-key-1234567890", "HF_SPACE_EDIT_ENABLED": True}
    base.update(cfg)
    return UnifiedVisionAdapter(base)


def test_adapter_edit_coverage_and_order():
    adapter = _adapter(CLOUDFLARE_ACCOUNT_ID="acct123", CLOUDFLARE_API_TOKEN="cf-token-abcdefghij")
    assert adapter.audit_task_coverage()["image_to_image"][:2] == ["cloudflare", "hfspace"]
    order, _ = adapter._filter_provider_order(["cloudflare", "hfspace", "novita"])
    assert order == ["cloudflare", "hfspace", "novita"]
    assert adapter.providers["cloudflare"].account_id == "acct123"
    assert adapter.audit_task_coverage()["text_to_image"] == ["cloudflare", "hfspace", "novita"]


def test_adapter_without_cloudflare_keys_still_has_hfspace():
    adapter = _adapter()
    assert "cloudflare" not in adapter.providers
    assert adapter.audit_task_coverage()["image_to_image"][0] == "hfspace"


def test_hfspace_can_be_disabled():
    assert "hfspace" not in _adapter(HF_SPACE_EDIT_ENABLED=False).audit_task_coverage()["image_to_image"]


def test_hot_reload_never_hands_novita_key_to_free_providers():
    cfg = {"VISION_ALLOWED_PROVIDERS": "cloudflare,hfspace,novita", "VISION_API_KEY": "novita-key-1234567890", "CLOUDFLARE_ACCOUNT_ID": "acct123", "CLOUDFLARE_API_TOKEN": "cf-token-abcdefghij"}
    adapter = UnifiedVisionAdapter(dict(cfg))
    adapter.update_config(dict(cfg))
    assert adapter.providers["cloudflare"].api_key == "cf-token-abcdefghij"
    assert adapter.providers["hfspace"].api_key == HFSPACE_ANONYMOUS_KEY
    assert adapter.providers["novita"].api_key == "novita-key-1234567890"


async def test_adapter_asks_cloudflare_again_after_a_quota_refusal(monkeypatch):
    """It says no in 0.3 s and may be back within hours; the stand-in takes 30 s."""
    adapter = _adapter(CLOUDFLARE_ACCOUNT_ID="acct123", CLOUDFLARE_API_TOKEN="cf-token-abcdefghij")

    asked = []

    async def cf_quota(request):
        asked.append(request.task)
        raise VisionError(message="4006", error_type=VisionErrorType.QUOTA_EXCEEDED, user_message="used up")

    async def hf_ok(request):
        return "hfspace_1"

    monkeypatch.setattr(adapter.providers["cloudflare"], "submit", cf_quota)
    monkeypatch.setattr(adapter.providers["hfspace"], "submit", hf_ok)
    for _ in range(2):
        response = await adapter.submit(VisionRequest(task=VisionTask.IMAGE_TO_IMAGE, prompt="make it blue", user_id="1", input_image_data=_png()))
        assert response.job_id == "hfspace:hfspace_1"
    assert len(asked) == 2 and adapter._quota_cooldown_remaining("cloudflare") == 0


def test_quota_cooldown_reaches_config():
    from bot.config import load_config

    assert "VISION_PROVIDER_QUOTA_COOLDOWN_S" in load_config()
    assert fep.CLOUDFLARE_INPUT_MAX_SIDE < 512


def test_free_edits_cost_nothing():
    from bot.vision.pricing_loader import get_pricing_table
    from bot.vision.types import VisionProvider

    table = get_pricing_table()
    for provider in (VisionProvider.CLOUDFLARE, VisionProvider.HFSPACE):
        assert table.estimate_cost(provider=provider, task=VisionTask.IMAGE_TO_IMAGE).to_float() == 0.0


def test_ledger_fsync_is_opt_in(monkeypatch, tmp_path):
    import os as _os

    from bot.vision import budget_manager_v2 as bm

    calls = []
    monkeypatch.setattr(bm.os, "fsync", lambda fd: calls.append(fd))
    monkeypatch.delenv("VISION_LEDGER_FSYNC", raising=False)
    manager = bm.VisionBudgetManager.__new__(bm.VisionBudgetManager)
    manager._append_jsonl(tmp_path / "a.jsonl", {"x": 1})
    manager._atomic_write_json(tmp_path / "b.json", {"x": 1})
    assert calls == [] and (tmp_path / "b.json").exists()
    monkeypatch.setenv("VISION_LEDGER_FSYNC", "true")
    manager._append_jsonl(tmp_path / "a.jsonl", {"x": 2})
    assert len(calls) == 1
    assert _os.path.getsize(tmp_path / "a.jsonl") > 0


# -- cloudflare model ladder: klein-9b first, klein-4b after -------------------------

_LADDER = "@cf/black-forest-labs/flux-2-klein-9b,@cf/black-forest-labs/flux-2-klein-4b"
_QUOTA = '{"errors":[{"code":4006,"message":"you have used up your daily free allocation of 10,000 neurons"}]}'
_OK = json.dumps({"result": {"image": "QUJD"}})


def test_default_ladder_is_9b_then_4b():
    plugin = CloudflareWorkersAIPlugin("cloudflare", {"account_id": "a"}, "t")
    assert plugin.models == ["@cf/black-forest-labs/flux-2-klein-9b", "@cf/black-forest-labs/flux-2-klein-4b"]


async def test_9b_used_first():
    session = _Session([_Resp(200, _OK)])
    job = await _cf(session, _LADDER).submit(_request())
    assert session.calls[0][1].endswith("flux-2-klein-9b")
    assert len(session.calls) == 1 and job


async def test_9b_quota_falls_to_4b_and_9b_is_asked_again():
    session = _Session([_Resp(429, _QUOTA), _Resp(200, _OK), _Resp(200, _OK)])
    plugin = _cf(session, _LADDER)
    job = await plugin.submit(_request())
    assert [c[1].rsplit("/", 1)[-1] for c in session.calls] == ["flux-2-klein-9b", "flux-2-klein-4b"]
    assert (await plugin.fetch_result(job)).metadata["model"].endswith("klein-4b")
    await plugin.submit(_request())
    assert session.calls[2][1].endswith("flux-2-klein-9b")


async def test_all_models_out_raises_quota():
    plugin = _cf(_Session([_Resp(429, _QUOTA), _Resp(429, _QUOTA)]), _LADDER)
    with pytest.raises(VisionError) as err:
        await plugin.submit(_request())
    assert err.value.error_type == VisionErrorType.QUOTA_EXCEEDED
    plugin.session.responses.append(_Resp(200, _OK))  # the allowance came back
    assert await plugin.submit(_request())


async def test_9b_outage_falls_through_but_auth_and_filter_do_not():
    session = _Session([_Resp(503, "down"), _Resp(200, _OK)])
    assert await _cf(session, _LADDER).submit(_request())
    for status, text, kind in ((401, "bad", VisionErrorType.AUTHENTICATION_ERROR), (400, "flagged nsfw", VisionErrorType.CONTENT_FILTERED)):
        session = _Session([_Resp(status, text)])
        with pytest.raises(VisionError) as err:
            await _cf(session, _LADDER).submit(_request())
        assert err.value.error_type == kind and len(session.calls) == 1


# -- cloudflare text-to-image (same ladder as edits) ---------------------------------


async def test_cloudflare_generation_has_no_input_image_and_keeps_size():
    session = _Session([_Resp(200, _OK)])
    job = await _cf(session, _LADDER).submit(_request(task=VisionTask.TEXT_TO_IMAGE, input_image_data=None, width=1344, height=768))
    fields = _form_fields(session.calls[0][2]["data"])
    assert "input_image_0" not in fields and fields["prompt"] == "make it blue"
    assert (fields["width"], fields["height"]) == ("1344", "768")
    assert session.calls[0][1].endswith("flux-2-klein-9b") and job


async def test_cloudflare_generation_clamps_size():
    session = _Session([_Resp(200, _OK)])
    await _cf(session).submit(_request(task=VisionTask.TEXT_TO_IMAGE, input_image_data=None, width=4096, height=4096))
    fields = _form_fields(session.calls[0][2]["data"])
    assert (fields["width"], fields["height"]) == ("1920", "1920")


async def test_ladder_rung_preferred_model_narrows_to_that_model():
    session = _Session([_Resp(429, _QUOTA)])
    plugin = _cf(session, _LADDER)
    with pytest.raises(VisionError) as err:  # one rung = one model; the adapter ladder moves on
        await plugin.submit(_request(task=VisionTask.TEXT_TO_IMAGE, input_image_data=None, preferred_model="@cf/black-forest-labs/flux-2-klein-9b"))
    assert err.value.error_type == VisionErrorType.QUOTA_EXCEEDED and len(session.calls) == 1
    session.responses.append(_Resp(200, _OK))
    await plugin.submit(_request(task=VisionTask.TEXT_TO_IMAGE, input_image_data=None, preferred_model="black-forest-labs/flux.1-dev"))
    assert session.calls[1][1].endswith("flux-2-klein-9b")  # another provider's model name is ignored


def _picture_ladder(monkeypatch, answers: dict, **cfg):
    """An adapter whose providers answer as told ("name": VisionErrorType or None), and who got asked."""
    asked = []
    adapter = _adapter(
        CLOUDFLARE_ACCOUNT_ID="acct123",
        CLOUDFLARE_API_TOKEN="made-up-" + "0123456789",
        **{"VISION_ALLOWED_PROVIDERS": "cloudflare,hfspace", "VISION_IMAGE_FALLBACK_MODELS": "cloudflare|@cf/x/one,cloudflare|@cf/x/two", **cfg},
    )

    def answer(name):
        async def submit(request, *_):
            asked.append((name, request.preferred_model))
            if answers[name]:
                raise VisionError(message=name, error_type=answers[name], user_message=f"{name} said no")
            return "1"

        return submit

    for name in answers:
        monkeypatch.setattr(adapter.providers[name], "submit", answer(name))
    return adapter, asked


_WORDS = VisionRequest(task=VisionTask.TEXT_TO_IMAGE, prompt="a lighthouse", user_id="1")


async def test_free_space_is_the_last_rung_for_pictures(monkeypatch):
    adapter, asked = _picture_ladder(monkeypatch, {"cloudflare": VisionErrorType.QUOTA_EXCEEDED, "hfspace": None})
    response = await adapter.submit(_WORDS)
    assert response.job_id == "hfspace:1"
    assert asked == [("cloudflare", "@cf/x/one"), ("cloudflare", "@cf/x/two"), ("hfspace", HF_PICTURE_SPACE)]


async def test_a_prompt_refused_by_a_filter_goes_no_further(monkeypatch):
    adapter, asked = _picture_ladder(monkeypatch, {"cloudflare": VisionErrorType.CONTENT_FILTERED, "hfspace": None})
    with pytest.raises(VisionError) as err:
        await adapter.submit(_WORDS)
    assert err.value.error_type == VisionErrorType.CONTENT_FILTERED
    assert asked == [("cloudflare", "@cf/x/one")]


async def test_when_every_rung_fails_the_first_reason_is_told(monkeypatch):
    adapter, _ = _picture_ladder(monkeypatch, {"cloudflare": VisionErrorType.QUOTA_EXCEEDED, "hfspace": VisionErrorType.PROVIDER_ERROR})
    with pytest.raises(VisionError) as err:
        await adapter.submit(_WORDS)
    assert err.value.user_message == "cloudflare said no"


@pytest.mark.parametrize("off", [{"HF_SPACE_EDIT_ENABLED": False}, {"VISION_ALLOWED_PROVIDERS": "cloudflare"}])
async def test_free_space_stays_out_when_switched_off(monkeypatch, off):
    adapter, asked = _picture_ladder(monkeypatch, {"cloudflare": VisionErrorType.QUOTA_EXCEEDED}, **off)
    with pytest.raises(VisionError):
        await adapter.submit(_WORDS)
    assert {name for name, _ in asked} == {"cloudflare"}


async def test_without_a_ladder_the_space_comes_after_the_paid_ones(monkeypatch):
    no = VisionErrorType.PROVIDER_ERROR
    adapter, asked = _picture_ladder(monkeypatch, {"cloudflare": no, "novita": no, "hfspace": None}, VISION_ALLOWED_PROVIDERS="cloudflare,hfspace,novita", VISION_IMAGE_FALLBACK_MODELS="")
    assert (await adapter.submit(_WORDS)).job_id == "hfspace:1"
    assert list(dict.fromkeys(name for name, _ in asked)) == ["cloudflare", "novita", "hfspace"]


async def test_adapter_t2i_ladder_cloudflare_then_nvidia(monkeypatch):
    ladder = "cloudflare|@cf/black-forest-labs/flux-2-klein-9b,cloudflare|@cf/black-forest-labs/flux-2-klein-4b,nvidia|black-forest-labs/flux.1-dev"
    adapter = _adapter(
        CLOUDFLARE_ACCOUNT_ID="acct123",
        CLOUDFLARE_API_TOKEN="cf-token-abcdefghij",
        VISION_ALLOWED_PROVIDERS="cloudflare,nvidia",
        NVIDIA_NIM_API_KEY="nvapi-1234567890abc",
        VISION_IMAGE_FALLBACK_MODELS=ladder,
    )
    tried = []

    async def cf_out(request):
        tried.append(("cloudflare", request.preferred_model))
        raise VisionError(message="4006", error_type=VisionErrorType.QUOTA_EXCEEDED, user_message="used up")

    async def nim_ok(request):
        tried.append(("nvidia", request.preferred_model))
        return "nim_1"

    monkeypatch.setattr(adapter.providers["cloudflare"], "submit", cf_out)
    monkeypatch.setattr(adapter.providers["nvidia"], "submit", nim_ok)
    response = await adapter.submit(VisionRequest(task=VisionTask.TEXT_TO_IMAGE, prompt="a cat", user_id="1"))
    assert response.job_id == "nvidia:nim_1"
    assert [p for p, _ in tried] == ["cloudflare", "cloudflare", "nvidia"]


# -- unchanged-output detection (2026-10-24: "make the vial say estrogen" came back identical) --
def _scene(with_hat=False, quality=90) -> bytes:
    from PIL import ImageDraw

    img = Image.new("RGB", (800, 600), (200, 180, 150))
    draw = ImageDraw.Draw(img)
    draw.ellipse((300, 150, 500, 450), fill=(120, 80, 60))
    if with_hat:
        draw.rectangle((300, 90, 500, 170), fill=(20, 140, 40))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


async def test_edit_is_unchanged_detects_reencode_but_not_a_real_edit():
    from bot.vision.free_edit_providers import edit_is_unchanged

    assert await edit_is_unchanged(_scene(), _scene(quality=60))  # same picture, re-encoded
    assert not await edit_is_unchanged(_scene(), _scene(with_hat=True))  # an object added
    assert not await edit_is_unchanged(_scene(), b"not an image")  # undecodable: let it through


def _hf_round(body):
    url = "https://x.hf.space/gradio_api/file=/tmp/out.webp"
    return [
        _Resp(200, json.dumps({"event_id": "ev"})),
        _Resp(200, lines=[_finished({"data": [{"url": url}, 1]})]),
        _Resp(200, body=body, headers={"Content-Type": "image/jpeg"}),
    ]


async def test_hfspace_unchanged_retries_firmer_then_succeeds():
    src = _scene()
    session = _Session([_Resp(200, json.dumps(["/tmp/in.jpg"])), *_hf_round(src), *_hf_round(_scene(with_hat=True))])
    plugin = _hf(session)
    job = await plugin.submit(_request(input_image_data=src, prompt="add a green hat"))
    prompts = [c[2]["json"]["data"][1] for c in session.calls if c[1].endswith("/call/infer")]
    assert prompts[0] == "add a green hat" and prompts[1].startswith("add a green hat. Make this change clearly")
    assert (await plugin.fetch_result(job)).assets


async def test_hfspace_unchanged_twice_raises_clear_error():
    from bot.vision.free_edit_providers import UNCHANGED_USER_MESSAGE

    src = _scene()
    session = _Session([_Resp(200, json.dumps(["/tmp/in.jpg"])), *_hf_round(src), *_hf_round(src)])
    with pytest.raises(VisionError) as err:
        await _hf(session).submit(_request(input_image_data=src))
    assert err.value.error_type == VisionErrorType.PROVIDER_ERROR and err.value.user_message == UNCHANGED_USER_MESSAGE


async def test_cloudflare_unchanged_falls_to_next_model():
    src = _scene()
    same = await asyncio.to_thread(picture.for_edit, src, fep.CLOUDFLARE_INPUT_MAX_SIDE, fep.INPUT_JPEG_QUALITY)
    ok = json.dumps({"result": {"image": base64.b64encode(_scene(with_hat=True)).decode()}})
    noop = json.dumps({"result": {"image": base64.b64encode(same[0]).decode()}})
    session = _Session([_Resp(200, noop), _Resp(200, ok)])
    plugin = _cf(session, models="@cf/black-forest-labs/flux-2-klein-9b,@cf/black-forest-labs/flux-2-klein-4b")
    job = await plugin.submit(_request(input_image_data=src))
    assert len(session.calls) == 2 and "klein-4b" in session.calls[1][1]
    assert (await plugin.fetch_result(job)).metadata["model"].endswith("klein-4b")


@pytest.mark.parametrize("kind", [VisionErrorType.PROVIDER_ERROR, VisionErrorType.CONTENT_FILTERED, VisionErrorType.QUOTA_EXCEEDED])
async def test_an_empty_paid_account_does_not_hide_the_reason(monkeypatch, kind):
    """In 3 of 6 failed live edits people read about Novita's balance, not why the free makers failed."""
    adapter = _adapter(CLOUDFLARE_ACCOUNT_ID="acct123", CLOUDFLARE_API_TOKEN="cf-token-abcdefghij")

    async def reason(request, *_):
        raise VisionError(message="no", error_type=kind, user_message="the real reason")

    async def empty(request, *_):
        raise VisionError(message="NOT_ENOUGH_BALANCE", error_type=VisionErrorType.QUOTA_EXCEEDED, user_message="out of credit")

    for name in list(adapter.providers):
        monkeypatch.setattr(adapter.providers[name], "submit", reason if name in ("cloudflare", "hfspace") else empty)
    with pytest.raises(VisionError) as err:
        await adapter.submit(VisionRequest(task=VisionTask.IMAGE_TO_IMAGE, prompt="make the vial say estrogen", user_id="1", input_image_data=_png()))
    assert err.value.user_message == "the real reason"
