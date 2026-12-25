"""Reasoning-effort policy with per-model fallback when a model needs reasoning on. [REH][IV][CMV]

Default REASONING_EFFORT is "none": reasoning off (NIM: enable_thinking=false,
OpenRouter: reasoning.effort=none). Some models break when reasoning is off:

1. The provider rejects the request because reasoning is mandatory
   (OpenRouter: "Reasoning is mandatory for this endpoint and cannot be disabled").
   -> retry the same model with REASONING_FALLBACK_EFFORT and remember it.
2. The provider rejects the reasoning parameter itself (live 2026-12-14:
   step-5 on NIM, 400 "Unsupported parameter(s): `reasoning_budget`"; 2026-12-25:
   Mistral on Cloudflare, 400 "chat_template is not supported for Mistral tokenizers").
   -> retry the same model with no reasoning parameters and remember it.
3. The model answers with empty content while reasoning is off.
   -> retry once with reasoning on; remember only if that retry returns text
      (an empty retry is a refusal/outage, not a reasoning requirement).

Memory is per (provider, model), process-local, and expires after
REASONING_MEMORY_TTL_S so a provider fix is picked up without a restart.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from bot.utils.logging import get_logger

logger = get_logger(__name__)

MODE_REQUIRED = "required"
MODE_NO_PARAMS = "no_params"
DEFAULT_FALLBACK_EFFORT = "low"
DEFAULT_MEMORY_TTL_S = 6 * 3600.0
_REASONING_KEYS = ("reasoning", "chat_template_kwargs", "reasoning_effort")

_REQUIRED_RE = re.compile(
    r"reasoning (is )?(mandatory|required)|cannot be disabled|thinking (is )?(mandatory|required)|"
    r"(must|requires?) (enable|have) (reasoning|thinking)|does not support disabling (reasoning|thinking)|"
    r"(reasoning|thinking) can ?not be (turned )?off",
    re.I,
)
_PARAM_RE = re.compile(r"reasoning_effort|reasoning_budget|enable_thinking|chat_template|\breasoning\b", re.I)
_REJECT_RE = re.compile(r"unsupported|not supported|invalid|unrecognized|unknown|extra (inputs|fields)|not permitted|validation", re.I)

_memory: dict[tuple[str, str], tuple[str, float]] = {}


def _key(provider: str | None, model: str | None) -> tuple[str, str]:
    return (str(provider or "").strip().lower(), str(model or "").strip())


def mode_for(provider: str | None, model: str | None) -> str:
    """Remembered mode for this model, or "" (use configured effort)."""
    entry = _memory.get(_key(provider, model))
    if not entry:
        return ""
    mode, expires = entry
    if time.monotonic() >= expires:
        _memory.pop(_key(provider, model), None)
        return ""
    return mode


def remember(provider: str | None, model: str | None, mode: str, cfg: dict[str, Any] | None = None) -> None:
    ttl = _float_cfg(cfg or {}, "REASONING_MEMORY_TTL_S", DEFAULT_MEMORY_TTL_S)
    _memory[_key(provider, model)] = (mode, time.monotonic() + ttl)
    logger.warning("reasoning.fallback_remembered provider=%s model=%s mode=%s ttl_s=%.0f", provider, model, mode, ttl)


def reset() -> None:
    _memory.clear()


def _float_cfg(cfg: dict[str, Any], key: str, default: float) -> float:
    try:
        return float(cfg.get(key) or os.getenv(key) or default)
    except (TypeError, ValueError):
        return default


def fallback_effort(cfg: dict[str, Any]) -> str:
    """Effort used when a model needs reasoning on; never "none". [IV]"""
    from bot.openai_backend import REASONING_EFFORT_LEVELS

    raw = str(cfg.get("REASONING_FALLBACK_EFFORT") or os.getenv("REASONING_FALLBACK_EFFORT") or "").strip().lower()
    return raw if raw in REASONING_EFFORT_LEVELS and raw != "none" else DEFAULT_FALLBACK_EFFORT


def body_for(provider: str | None, model: str | None, cfg: dict[str, Any], mode: str | None = None) -> dict[str, Any]:
    """Reasoning extra_body for this call, after any remembered fallback."""
    from bot.openai_backend import _nim_reasoning_extra_body, _reasoning_exclude_extra_body

    mode = mode_for(provider, model) if mode is None else mode
    if mode == MODE_NO_PARAMS:
        return {}
    if mode == MODE_REQUIRED:
        cfg = {**cfg, "REASONING_EFFORT": fallback_effort(cfg), "NIM_THINKING": "1", "NIM_VL_THINKING": ""}
    return _reasoning_exclude_extra_body(provider, cfg) or _nim_reasoning_extra_body(provider, cfg) or {}


def reasoning_disabled(body: dict[str, Any]) -> bool:
    """True when the body turns reasoning off."""
    if (body.get("chat_template_kwargs") or {}).get("enable_thinking") is False:
        return True
    if str(body.get("reasoning_effort") or "").lower() == "none":
        return True
    reasoning = body.get("reasoning") or {}
    return str(reasoning.get("effort") or "").lower() == "none" or reasoning.get("enabled") is False


def classify_error(exc: BaseException) -> str:
    """MODE_REQUIRED / MODE_NO_PARAMS when the error is about reasoning, else ""."""
    text = str(exc)
    body = getattr(exc, "body", None)
    if body:
        text = f"{text} {body}"
    if _REQUIRED_RE.search(text):
        return MODE_REQUIRED
    status = getattr(exc, "status_code", None)
    if status in (400, 422) and _PARAM_RE.search(text) and _REJECT_RE.search(text):
        return MODE_NO_PARAMS
    return ""


def response_empty(resp: Any) -> bool:
    """No text and no tool calls in the first choice."""
    try:
        msg = resp.choices[0].message
    except Exception:  # noqa: BLE001
        return False
    if getattr(msg, "tool_calls", None):
        return False
    content = getattr(msg, "content", None)
    return not (isinstance(content, str) and content.strip())


def _with_body(kwargs: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    out = dict(kwargs)
    other = {k: v for k, v in (out.pop("extra_body", None) or {}).items() if k not in _REASONING_KEYS}
    merged = {**body, **other}
    if merged:
        out["extra_body"] = merged
    return out


async def create_with_reasoning_fallback(
    create: Callable[..., Awaitable[Any]],
    provider: str | None,
    model: str | None,
    cfg: dict[str, Any],
    /,
    **kwargs: Any,
) -> Any:
    """Call ``create`` with the reasoning body; on a reasoning failure retry the model once. [REH]

    Reasoning keys already in ``kwargs['extra_body']`` are replaced by the policy.
    """
    body = body_for(provider, model, cfg)
    try:
        resp = await create(**_with_body(kwargs, body))
    except Exception as exc:
        mode = classify_error(exc)
        if not mode or (mode == MODE_REQUIRED and not reasoning_disabled(body)) or (mode == MODE_NO_PARAMS and not body):
            raise
        remember(provider, model, mode, cfg)
        logger.warning("reasoning.retry provider=%s model=%s mode=%s error=%s", provider, model, mode, str(exc)[:200])
        return await create(**_with_body(kwargs, body_for(provider, model, cfg, mode)))
    if not (reasoning_disabled(body) and response_empty(resp)):
        return resp
    logger.warning("reasoning.retry provider=%s model=%s mode=%s reason=empty_with_reasoning_off", provider, model, MODE_REQUIRED)
    retry = await create(**_with_body(kwargs, body_for(provider, model, cfg, MODE_REQUIRED)))
    if not response_empty(retry):
        remember(provider, model, MODE_REQUIRED, cfg)
    return retry
