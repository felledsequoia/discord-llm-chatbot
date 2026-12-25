"""Per-model reasoning fallback when a model breaks with reasoning off. [REH]"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bot import reasoning_policy as rp

NIM_OFF = {"chat_template_kwargs": {"enable_thinking": False}}
NIM_LOW = {"chat_template_kwargs": {"enable_thinking": True}, "reasoning_effort": "low"}


class _HTTPError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status
        self.body = {"message": message}


def _resp(content: str | None, tool_calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))])


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for key in ("REASONING_EFFORT", "NIM_THINKING", "NIM_VL_THINKING", "REASONING_FALLBACK_EFFORT", "REASONING_MEMORY_TTL_S"):
        monkeypatch.delenv(key, raising=False)
    rp.reset()
    yield
    rp.reset()


def _recorder(*results):
    sent: list[dict] = []
    queue = list(results)

    async def create(**kwargs):
        sent.append(kwargs)
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    return create, sent


CFG = {"REASONING_EFFORT": "none"}


def test_default_effort_is_none():
    from bot.config._base import _build_config

    cfg = _build_config(lambda key, default=None: default)
    assert cfg["REASONING_EFFORT"] == "none"
    assert cfg["REASONING_FALLBACK_EFFORT"] == "low"


async def test_reasoning_off_passes_through_when_model_answers():
    create, sent = _recorder(_resp("pong"))
    out = await rp.create_with_reasoning_fallback(create, "nvidia", "m", CFG, model="m", messages=[])
    assert out.choices[0].message.content == "pong"
    assert sent[0]["extra_body"] == NIM_OFF
    assert rp.mode_for("nvidia", "m") == ""


async def test_mandatory_reasoning_error_retries_with_fallback_and_remembers():
    err = _HTTPError(400, "Reasoning is mandatory for this endpoint and cannot be disabled.")
    create, sent = _recorder(err, _resp("pong"), _resp("pong again"))
    out = await rp.create_with_reasoning_fallback(create, "openrouter", "r1", CFG, model="r1", messages=[])
    assert out.choices[0].message.content == "pong"
    assert sent[0]["extra_body"] == {"reasoning": {"effort": "none"}}
    assert sent[1]["extra_body"] == {"reasoning": {"effort": "low"}}
    assert rp.mode_for("openrouter", "r1") == rp.MODE_REQUIRED
    # Next call goes straight to reasoning on: no wasted failing request.
    await rp.create_with_reasoning_fallback(create, "openrouter", "r1", CFG, model="r1", messages=[])
    assert sent[2]["extra_body"] == {"reasoning": {"effort": "low"}}


@pytest.mark.parametrize(
    "refusal",
    [
        "Validation: Unsupported parameter(s): `chat_template_kwargs`",
        "chat_template is not supported for Mistral tokenizers. (parameter=chat_template)",  # Cloudflare, 2026-12-25
    ],
)
async def test_unsupported_reasoning_param_retries_without_params(refusal: str):
    err = _HTTPError(400, refusal)
    create, sent = _recorder(err, _resp("pong"))
    out = await rp.create_with_reasoning_fallback(create, "nvidia", "step", CFG, model="step", messages=[], extra_body={"top_k": 5})
    assert out.choices[0].message.content == "pong"
    assert sent[0]["extra_body"] == {**NIM_OFF, "top_k": 5}
    assert sent[1]["extra_body"] == {"top_k": 5}  # non-reasoning extras kept
    assert rp.mode_for("nvidia", "step") == rp.MODE_NO_PARAMS


async def test_empty_with_reasoning_off_retries_with_reasoning_on():
    create, sent = _recorder(_resp(""), _resp("real answer"))
    out = await rp.create_with_reasoning_fallback(create, "nvidia", "m", CFG, model="m", messages=[])
    assert out.choices[0].message.content == "real answer"
    assert sent[1]["extra_body"] == NIM_LOW
    assert rp.mode_for("nvidia", "m") == rp.MODE_REQUIRED


async def test_empty_twice_is_not_remembered_as_reasoning_required():
    create, sent = _recorder(_resp(""), _resp(None))
    out = await rp.create_with_reasoning_fallback(create, "nvidia", "m", CFG, model="m", messages=[])
    assert rp.response_empty(out)
    assert len(sent) == 2
    assert rp.mode_for("nvidia", "m") == ""


async def test_tool_call_reply_is_not_empty():
    create, sent = _recorder(_resp(None, tool_calls=[object()]))
    await rp.create_with_reasoning_fallback(create, "nvidia", "m", CFG, model="m", messages=[])
    assert len(sent) == 1


async def test_unrelated_errors_propagate_without_retry():
    create, sent = _recorder(_HTTPError(429, "rate limited"))
    with pytest.raises(_HTTPError):
        await rp.create_with_reasoning_fallback(create, "nvidia", "m", CFG, model="m", messages=[])
    assert len(sent) == 1


async def test_mandatory_error_when_reasoning_already_on_propagates():
    create, sent = _recorder(_HTTPError(400, "reasoning is required"))
    with pytest.raises(_HTTPError):
        await rp.create_with_reasoning_fallback(create, "nvidia", "m", {"REASONING_EFFORT": "high"}, model="m", messages=[])
    assert len(sent) == 1


async def test_memory_expires(monkeypatch):
    rp.remember("nvidia", "m", rp.MODE_REQUIRED, {"REASONING_MEMORY_TTL_S": 0.0001})
    import time

    time.sleep(0.01)
    assert rp.mode_for("nvidia", "m") == ""


def test_fallback_effort_never_none():
    assert rp.fallback_effort({"REASONING_FALLBACK_EFFORT": "none"}) == "low"
    assert rp.fallback_effort({"REASONING_FALLBACK_EFFORT": "high"}) == "high"
