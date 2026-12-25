"""Bounded tool-calling conversation loop.
[CA][REH][PA][CMV][SFT].

Deliberately a *parallel* path rather than a change to
``generate_openai_response``: that function always rebuilds a fixed
system/user message array and treats an empty ``content`` as a hard error --
which is exactly what a tool call looks like. Wiring tools through it would
make the first tool call burn every rung of the fallback ladder. This module
therefore owns its own messages array and its own response handling, and the
ordinary text path keeps working byte-for-byte as before.

On any failure this returns None so the caller can fall back to the normal
flow; a tool loop must never be the reason a user gets no reply.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass
from functools import partial
from types import SimpleNamespace
from datetime import UTC, datetime
from typing import Any

import httpx

from bot import openrouter_quota, reasoning_policy
from bot.config.prompts import home_now, render_prompt_vars
from bot.utils.logging import get_logger

from .builtins.local_time import asked_time
from .hedge import first_reply
from .registry import ALLOWED_TOOL_NAMES, execute_tool, get_registry
from bot.core.refusals import is_refusal
from bot.public_output import SAFE_FALLBACK_MESSAGE, without_thinking
from bot.time_budget import DISPATCH_RESERVE_S, LADDER_MIN_BUDGET_S, remaining_seconds
from .scout import lookup_or_reply, scout
from .textual_calls import TextualCall, find_textual_calls, strip_textual_calls
from .types import ToolContext

logger = get_logger(__name__)

# Hard cap on model round-trips per user message. Each iteration is a full
# completion, so this bounds both latency and spend. [CMV][PA]
DEFAULT_MAX_ITERATIONS = 3

# Whole-loop wall clock. [CMV]
DEFAULT_TIMEOUT_S = 90.0

# Per-completion cap inside the loop: one hung provider must not eat the whole
# loop budget (live: nemotron-3-ultra on NIM held a call for the full 90s, then
# the text ladder had 140s left of 240). Of 397 live answers p95 was 9.9s and two
# took over 20s, so a longer wait is nearly always a hang.
# Env: TOOLS_CALL_TIMEOUT_S. [REH][PA]
DEFAULT_CALL_TIMEOUT_S = 20.0
# Do not start another candidate with less than this left. [CMV]
MIN_NEXT_CALL_S = 5.0

# A model silent for this long gets a rival: the same request also goes to a NIM
# rung (to one more after as long again), and the first reply wins. Of 432 live
# calls (Dec 15-25) half answered in 2.1s, but one in ten needed over 8s and 4% hung
# until the cap above. The NIM rung answers the same request in 1.3s (max 3.6s of 15).
# Env: TOOLS_HEDGE_AFTER_S, 0 = off. [PA][REH]
DEFAULT_HEDGE_AFTER_S = 5.0
# NIM calls are free and have no daily quota. A second OpenRouter call would cost
# money, or spend the shared ":free" quota twice for one message. [CMV]
_HEDGE_PROVIDER = "nvidia"

# Longest wait for the scout (scout.py), which runs next to the first persona call.
# Env: TOOLS_SCOUT_TIMEOUT_S, 0 = off. [PA][REH]
DEFAULT_SCOUT_TIMEOUT_S = 3.0

# Budget for tool output appended during one turn (the persona prompt and
# history are excluded: the persona alone is ~16k chars). [PA]
MAX_TOOL_OUTPUT_CHARS = 16000


def _provider_of(cfg: dict[str, Any]) -> str:
    """Provider name of the tool client's endpoint (OPENAI_API_BASE)."""
    base = str(cfg.get("OPENAI_API_BASE") or "").lower()
    return "openrouter" if "openrouter" in base else ("nvidia" if "nvidia.com" in base else "openai")


def _client_for(cfg: dict[str, Any], timeout_s: float) -> tuple[Any, str]:
    """Build (client, model) for the tool-capable completion. [PA]

    Reuses openai_backend's cached client factory so the connection pool stays
    warm and the Synology SSL workaround applies.
    """
    from bot.openai_backend import _make_openai_async_client, _resolve_openai_compatible_endpoint

    provider = _provider_of(cfg)
    api_key, base_url, _ = _resolve_openai_compatible_endpoint(provider, cfg)

    model = (cfg.get("TOOLS_MODEL") or "").strip() or cfg.get("OPENAI_TEXT_MODEL") or ""
    if _is_auto(cfg):
        discovered = _discovered_tool_models()
        model = discovered[0] if discovered else ""
    client = _make_openai_async_client(
        api_key=api_key,
        base_url=base_url,
        timeout=httpx.Timeout(timeout_s),
        max_retries=0,
    )
    return client, model


# Cap on models tried when the tool-capable model errors (404, 429, ...). [CMV]
MAX_MODEL_FALLBACKS = 3

# Other-provider rungs (e.g. "nvidia|model" from TEXT_FALLBACK_MODELS) appended
# after the same-provider candidates, so OpenRouter running dry falls to NIM
# instead of dropping tools for the turn. Three, because then one can be gone and
# a slow model still gets a rival. [REH]
MAX_CROSS_PROVIDER_FALLBACKS = 3
_CROSS_PROVIDERS = frozenset({"openrouter", "nvidia"})


def _split_entry(entry: str, provider: str) -> tuple[str, str]:
    """(provider, model) of a candidate; plain names belong to the primary provider."""
    prov, sep, name = entry.partition("|")
    return (prov.strip().lower(), name.strip()) if sep else (provider, entry)


def _is_benched_entry(entry: str, provider: str) -> bool:
    return openrouter_quota.is_benched(*_split_entry(entry, provider))


def _is_free_entry(entry: str, provider: str) -> bool:
    return openrouter_quota.is_free_model(*_split_entry(entry, provider))


def _is_hung(entry: str, provider: str) -> bool:
    """The text ladder's breaker is open: this model just hung, kept failing or is gone. [PA]"""
    from bot.enhanced_retry import get_retry_manager

    return get_retry_manager().is_benched(":".join(_split_entry(entry, provider)))


def _bench_hung(entry: str, provider: str) -> None:
    """Tell the shared breaker, so neither the next message nor the ladder waits again. [PA]"""
    from bot.enhanced_retry import get_retry_manager

    get_retry_manager().bench_after_timeout(":".join(_split_entry(entry, provider)))


def _bench_if_gone(entry: str, provider: str, error: Exception) -> None:
    """Tell the shared breaker when ``error`` says that the provider withdrew this model. [REH]

    "No endpoints found that support tool use" is no such error: that model still
    answers on the text ladder.
    """
    from bot.enhanced_retry import get_retry_manager, is_dead_model_error

    if is_dead_model_error(error) and "support tool" not in str(error).lower():
        get_retry_manager().bench_gone(":".join(_split_entry(entry, provider)), error)


def _provider_client(provider: str, cfg: dict[str, Any], timeout_s: float) -> tuple[Any, str]:
    """(client, resolved provider name) for a cross-provider rung."""
    from bot.openai_backend import _make_openai_async_client, _resolve_openai_compatible_endpoint

    api_key, base_url, resolved = _resolve_openai_compatible_endpoint(provider, cfg)
    client = _make_openai_async_client(api_key=api_key, base_url=base_url, timeout=httpx.Timeout(timeout_s), max_retries=0)
    return client, resolved


class _RoutingCompletions:
    """``chat.completions`` that sends ``provider|model`` entries to that provider. [REH]

    Plain model names go to the primary client unchanged, so the single-endpoint
    behaviour (and every test double) stays as it was.
    """

    def __init__(self, primary: Any, cfg: dict[str, Any], timeout_s: float) -> None:
        self._primary = primary
        self._cfg = cfg
        self._timeout_s = timeout_s

    async def create(self, **kwargs: Any) -> Any:
        prov, sep, name = str(kwargs.get("model") or "").partition("|")
        if not sep:
            # Primary endpoint: same reasoning body + per-model fallback. [REH]
            create = self._primary.chat.completions.create
            return await reasoning_policy.create_with_reasoning_fallback(create, _provider_of(self._cfg), kwargs.get("model"), self._cfg, **kwargs)
        client, provider = _provider_client(prov.strip().lower(), self._cfg, self._timeout_s)
        routed = dict(kwargs)
        routed["model"] = name.strip()
        return await reasoning_policy.create_with_reasoning_fallback(client.chat.completions.create, provider, routed["model"], self._cfg, **routed)


def _routing_client(primary: Any, cfg: dict[str, Any], timeout_s: float) -> Any:
    return SimpleNamespace(chat=SimpleNamespace(completions=_RoutingCompletions(primary, cfg, timeout_s)))


def _is_auto(cfg: dict[str, Any]) -> bool:
    """TOOLS_MODEL=auto (or unset with OPENAI_TEXT_MODEL=auto): follow discovery. [CMV]"""
    explicit = str(cfg.get("TOOLS_MODEL") or "").strip().lower()
    if explicit:
        return explicit == "auto"
    return str(cfg.get("OPENAI_TEXT_MODEL") or "").strip().lower() == "auto"


def _discovered_tool_models() -> list[str]:
    """Largest-first live free models that support tool calls (OpenRouter discovery)."""
    try:
        from bot.vision.free_text_discovery import get_cached_free_tool_models

        return get_cached_free_tool_models()
    except Exception as exc:  # noqa: BLE001 - discovery is optional; fall back to config
        logger.debug("tools.discovery_unavailable error=%s", exc)
        return []


def _model_candidates(cfg: dict[str, Any], primary: str) -> list[str]:
    """Primary model, same-provider fallbacks, then other-provider rungs. [REH]

    TOOLS_FALLBACK_MODELS (comma list) wins; otherwise the entries of
    TEXT_FALLBACK_MODELS ("provider|model,..."): same-provider ones as plain
    names, other providers as "provider|model" (routed by _RoutingCompletions).
    OpenRouter ":free" entries are dropped while the shared daily quota is spent.
    """
    provider = _provider_of(cfg)
    explicit = str(cfg.get("TOOLS_FALLBACK_MODELS") or "").strip()
    cross: list[str] = []
    if explicit:
        extras = [m.strip() for m in explicit.split(",")]
    else:
        extras = []
        for entry in str(cfg.get("TEXT_FALLBACK_MODELS") or "").strip().strip('"').split(","):
            prov, sep, model = entry.strip().partition("|")
            prov = prov.strip().lower()
            if not sep or not model.strip():
                continue
            if prov == provider:
                extras.append(model.strip())
            elif prov in _CROSS_PROVIDERS:
                cross.append(f"{prov}|{model.strip()}")
    # Auto mode: the discovered ladder (largest live tool-capable model first)
    # leads, so a delisted/404 model never needs a manual .env edit. [REH]
    discovered = _discovered_tool_models() if _is_auto(cfg) else []
    ordered: list[str] = []
    for model in [primary, *discovered, *extras]:
        if model and model not in ordered and not _is_benched_entry(model, provider):
            ordered.append(model)
    tail = [m for m in cross if m not in ordered and not _is_benched_entry(m, provider)]

    # A model that just hung or is gone goes last, not away: it still beats no reply. It is
    # sorted before the cut, so that it does not take the place of a working one. [PA][REH]
    def working_first(entries: list[str]) -> list[str]:
        return sorted(entries, key=lambda entry: _is_hung(entry, provider))

    return working_first(working_first(ordered)[: MAX_MODEL_FALLBACKS + 1] + working_first(tail)[:MAX_CROSS_PROVIDER_FALLBACKS])


def _synthetic_calls(calls: list[TextualCall], iteration: int) -> list[Any]:
    """Tool calls the model wrote as text, shaped like SDK tool calls. [REH]"""
    return [
        SimpleNamespace(
            id=f"textcall_{iteration}_{i}",
            function=SimpleNamespace(name=call.name, arguments=json.dumps(call.arguments)),
        )
        for i, call in enumerate(calls)
    ]


async def run_textual_calls(calls: list[TextualCall], ctx: ToolContext) -> str:
    """Run text-written tool calls side by side; return their results as one context block. [PA]"""

    async def run(call: TextualCall) -> str:
        logger.info("tool.call.textual name=%s args=%s", call.name, str(call.arguments)[:200])
        result = await execute_tool(call.name, call.arguments, ctx)
        return f"[{call.name} result]\n{result.to_message_content()}"

    return "\n\n".join(await asyncio.gather(*map(run, calls)))


def _default_system_prompt(cfg: dict[str, Any]) -> str | None:
    """The configured persona file, so tool replies stay in voice. ``_build_messages`` fills in its clock."""
    path = cfg.get("PROMPT_FILE")
    if not path:
        return None
    try:
        from bot.openai_backend import _load_prompt_cached

        return _load_prompt_cached(path)
    except Exception as exc:  # [REH] a missing persona must not block the loop  # noqa: BLE001
        logger.debug("tools.prompt_file_unavailable error=%s", exc)
        return None


# First of three layers against chain-of-thought reaching the user. This one
# just reduces how often the model deliberates instead of answering; the real
# guarantees are _is_reasoning_leak (detection) and _force_answer (recovery)
# below, because a prompt directive alone cannot be relied upon. [REH][CMV]
TOOL_OUTPUT_DIRECTIVE = (
    "You have tools available. Call them when they help, then reply to the user directly.\n"
    "Today is {today}. Your training data is out of date: games, consoles, ports, news and prices have come out "
    "or changed since then. Anything a search result dates before today has ALREADY happened -- say it came out "
    "or happened, never that it is upcoming. The newest one you remember of anything is rarely the newest one now: "
    "take it from the results.\n"
    "If the answer could depend on anything recent, or a user tells you something you don't recognise or believe "
    "is wrong, search before answering -- never argue against a user from memory alone. When search results "
    "contradict your memory (release dates, whether a console or game exists yet), the search results are right "
    "and your memory is wrong; answer from the results. Never say a console, game, product or event doesn't exist "
    "or hasn't happened yet unless you searched for that exact thing and found nothing.\n"
    "Searching is for checking things that change. Don't search for general knowledge you already know well "
    "(science, history, how-tos, food safety) -- just answer. If a search finds nothing useful, don't give up: "
    "answer from your own knowledge. Never reply that you couldn't find something when you know the answer.\n"
    "When your answer relies on a search, add the single best source link at the end in angle brackets, "
    "like <https://example.com>.\n"
    "Give only the final answer. Do not narrate your reasoning, do not restate the question, "
    "do not describe which tools you called or quote their parameters, and do not think out loud."
)


def _tool_directive(now: datetime | None = None) -> str:
    """The directive with today's date filled in, so search dates are read against now. [IV]"""
    now = now or datetime.now(UTC)
    return TOOL_OUTPUT_DIRECTIVE.format(today=now.strftime("%A %d %B %Y"))


# Sent when the model deliberated without producing an answer. Forcing a
# tool-free turn stops it re-entering the same loop of indecision. [REH]
FORCE_ANSWER_DIRECTIVE = (
    "Stop deliberating and answer now. Use the information gathered above where it helps; where it is missing "
    "or the searches found nothing, answer from your own knowledge instead -- do not say you couldn't find it. "
    "If something could have changed since your training, you may note that it's from memory. "
    "Reply with the final answer only. Say you don't know only if you genuinely don't."
)

# Second forced turn, after a tool call the model wrote as text was run. It
# must not ask for yet another search. [REH]
FINAL_ANSWER_DIRECTIVE = (
    "You have no tools now and no more searches will run: any tool call you write is discarded and the user sees "
    "nothing. Write the answer itself in plain prose, from the results above plus your own knowledge, "
    "estimating where exact figures are missing."
)


def _build_messages(prompt: str, system_prompt: str | None, context: str | None, looked_up: str | None = None, memories: str | None = None) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": render_prompt_vars(system_prompt)})
    messages.append({"role": "system", "content": _tool_directive(home_now(system_prompt))})
    if memories:
        messages.append({"role": "system", "content": memories})
    if context:
        messages.append({"role": "system", "content": f"PREVIOUS_CONVERSATION_HISTORY:\n{context}"})
    if looked_up:
        messages.append({"role": "system", "content": f"Looked up just now, use it as it is: {looked_up}"})
    messages.append({"role": "user", "content": prompt})
    return messages


def _parse_arguments(raw: Any) -> dict[str, Any]:
    """Tool arguments arrive as a JSON string. Malformed input is not fatal. [IV]"""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _tool_calls_of(response: Any) -> list[Any]:
    try:
        message = response.choices[0].message
    except (AttributeError, IndexError):
        return []
    return list(getattr(message, "tool_calls", None) or [])


def _reasoning_of(message: Any) -> str:
    """The provider's separate chain-of-thought field, if any."""
    reasoning = getattr(message, "reasoning", None) or ""
    if reasoning:
        return str(reasoning).strip()
    details = getattr(message, "reasoning_details", None) or []
    if isinstance(details, list):
        parts = [str(d.get("text", "")) for d in details if isinstance(d, dict)]
        return " ".join(p for p in parts if p).strip()
    return ""


def _extract(response: Any) -> tuple[str, str]:
    """Return (content, reasoning) for the assistant turn.

    Reasoning normally lands in its own field with clean content. But when the
    model deliberates without ever concluding, the provider duplicates the
    chain of thought into `content` verbatim -- that is the leak users see.
    Both values are returned so the caller can detect it exactly. [REH]
    """
    try:
        message = response.choices[0].message
    except (AttributeError, IndexError):
        return "", ""
    return without_thinking(getattr(message, "content", "") or ""), _reasoning_of(message)


# How much of the reasoning must prefix the content before we call it a leak.
# Verified live: the duplicate is byte-identical, so this is a safety margin
# for providers that append a partial trailer rather than an exact copy. [CMV]
_LEAK_PREFIX_CHARS = 200

# A dumped transcript is long; a real answer that merely coincides with a terse
# reasoning field is short. Requiring length removes the false positive where a
# brief reply like "Yes." equals its own reasoning. Observed leaks ran to
# ~1400 characters. [CMV]
_MIN_LEAK_CHARS = 200


def _is_unusable(content: str | None) -> bool:
    """The output sanitiser's stand-in for a leaked deliberation is not an answer. [REH]"""
    return (content or "").strip() == SAFE_FALLBACK_MESSAGE


def _is_reasoning_leak(content: str, reasoning: str) -> bool:
    """True when `content` is the model's deliberation rather than its answer.

    Exact, not heuristic: the provider emits the same text in both fields.
    """
    if not content or not reasoning:
        return False
    if len(content) < _MIN_LEAK_CHARS:
        return False
    if content == reasoning:
        return True
    head = reasoning[:_LEAK_PREFIX_CHARS]
    return len(head) >= _LEAK_PREFIX_CHARS and content.startswith(head)


def _reasoning_extra_body(cfg: dict[str, Any]) -> dict[str, Any]:
    """Reuse the backend's OpenRouter reasoning-exclusion request body."""
    try:
        from bot.openai_backend import _nim_reasoning_extra_body, _reasoning_exclude_extra_body

        provider = _provider_of(cfg)
        return _reasoning_exclude_extra_body(provider, cfg) or _nim_reasoning_extra_body(provider, cfg) or {}
    except Exception as exc:  # [REH]  # noqa: BLE001
        logger.debug("tools.reasoning_extra_body_unavailable error=%s", exc)
        return {}


def _assistant_turn(tool_calls: list[Any]) -> dict[str, Any]:
    """Echo the assistant's tool-call turn back into the transcript."""
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                },
            }
            for call in tool_calls
        ],
    }


def _transcript_size(messages: list[dict[str, Any]]) -> int:
    return sum(len(str(m.get("content") or "")) for m in messages)


async def _run_tool_calls(tool_calls: list[Any], ctx: ToolContext) -> list[dict[str, Any]]:
    """Run the requested tools side by side; their `tool` role turns, in the order asked for. [PA]"""

    async def run(call: Any) -> dict[str, Any]:
        name = getattr(getattr(call, "function", None), "name", "") or ""
        arguments = _parse_arguments(getattr(getattr(call, "function", None), "arguments", None))
        logger.info("tool.call name=%s args=%s", name, str(arguments)[:200])
        result = await execute_tool(name, arguments, ctx)
        return {"role": "tool", "tool_call_id": getattr(call, "id", ""), "content": result.to_message_content()}

    return await asyncio.gather(*map(run, tool_calls))


# [words](link), <link> or a bare link, with the space before it.
_LINK_RE = re.compile(r"\[(?P<words>[^\]\n]+)\]\(<?(?P<behind>https?://[^\s)>]+)>?\)|\s*<?(?P<bare>https?://[^\s<>]+)>?")
_LINK_START_RE = re.compile(r"^https?://(?:www\.)?")


def _without_invented_links(content: str, messages: list[dict[str, Any]]) -> str:
    """``content`` without the links that no tool, user or prompt mentioned. [IV]

    Asked for its best source after a search, the model sometimes writes an address that
    does not exist. When no tool gave it links, it may still write the ones it knows.
    """
    if not any(m.get("role") == "tool" and "://" in str(m.get("content")) for m in messages):
        return content
    seen = " ".join(str(m.get("content") or "") for m in messages)

    def keep(match: re.Match[str]) -> str:
        link = match["behind"] or match["bare"]
        if _LINK_START_RE.sub("", link).rstrip(".,;:!?)/*_") in seen:
            return match[0]
        logger.info("tools.invented_link link=%s", link[:120])
        return match["words"] or ""

    return _LINK_RE.sub(keep, content).strip() or content


def _call_budget(deadline: float, floor: float = 0.0, cap: float | None = None) -> float:
    """Seconds a single provider call may still take. [REH][PA]

    Bounded by the tool loop's own deadline AND the ambient request deadline
    (the router's MULTIMODAL_TOTAL_BUDGET_S wait_for), minus a dispatch reserve,
    and by ``cap`` (per-call limit) when given.
    The per-read httpx timeout alone does not stop a slow streamed response from
    outliving the outer wait_for, so every call is wrapped in asyncio.wait_for.
    """
    left = deadline - time.monotonic()
    ambient = remaining_seconds()
    if ambient is not None:
        left = min(left, ambient - DISPATCH_RESERVE_S)
    if cap is not None and cap > 0:
        left = min(left, cap)
    return max(floor, left)


async def _bounded_create(client: Any, kwargs: dict[str, Any], deadline: float, floor: float = 0.0, cap: float | None = None) -> Any:
    """chat.completions.create, cut off at the remaining budget. Raises TimeoutError. [REH]"""
    budget = _call_budget(deadline, floor, cap)
    if budget <= 0:
        raise TimeoutError("tool loop budget exhausted")
    return await asyncio.wait_for(client.chat.completions.create(**kwargs), timeout=budget)


@dataclass
class _Candidates:
    """The models that can still answer this message; ``models[0]`` is asked first. [REH][PA]"""

    client: Any
    models: list[str]
    provider: str
    deadline: float
    call_cap: float
    hedge_after: float

    async def reply(self, request: dict[str, Any], iteration: int) -> Any | None:
        """Response of the first model that gives one, which then leads ``models``.

        None when no model or no time is left, so the caller falls back to the
        ordinary flow.
        """
        while self.models:
            won = await first_reply(partial(self._ask, request, iteration), self.models[0], self._rivals(), self.hedge_after)
            if won:
                lead, response = won
                self.models[:] = [lead, *(m for m in self.models if m != lead)]
                return response
            if _call_budget(self.deadline) <= MIN_NEXT_CALL_S:
                return None
            if self.models:
                logger.info("tools.model_fallback next=%s", self.models[0])
        return None

    def _rivals(self) -> list[str]:
        """The NIM rungs to ask as well while ``models[0]`` is silent; none if hedging is off."""
        return self.nim_rungs(self.models[1:]) if self.hedge_after > 0 else []

    def nim_rungs(self, among: list[str]) -> list[str]:
        """The NIM models that did not just hang and are not gone."""
        return [m for m in among if _split_entry(m, self.provider)[0] == _HEDGE_PROVIDER and not _is_hung(m, self.provider)]

    async def scout_call(self, **request: Any) -> Any:
        """One call for the scout. It too skips a withdrawn model from then on. [REH]"""
        try:
            return await self.client.chat.completions.create(**request)
        except Exception as exc:
            _bench_if_gone(request["model"], self.provider, exc)
            raise

    async def _ask(self, request: dict[str, Any], iteration: int, model: str) -> Any | None:
        """One call, cut off at the per-call cap. A model that fails leaves ``models``."""
        full_window = _call_budget(self.deadline, cap=self.call_cap) >= self.call_cap
        try:
            return await _bounded_create(self.client, {**request, "model": model}, self.deadline, cap=self.call_cap)
        except TimeoutError:
            logger.warning("tools.completion_timeout iteration=%d model=%s", iteration, model)
            if full_window:
                _bench_hung(model, self.provider)
            self._drop(model)
        except Exception as exc:  # [REH] provider 404/429, or no tool support  # noqa: BLE001
            logger.warning("tools.completion_failed iteration=%d model=%s error=%s", iteration, model, exc)
            _bench_if_gone(model, self.provider, exc)
            quota_spent = openrouter_quota.is_quota_error(exc) and _is_free_entry(model, self.provider)
            if quota_spent:
                openrouter_quota.note_quota_exhausted(exc)
            self._drop(model, every_free=quota_spent)
        return None

    def _drop(self, model: str, every_free: bool = False) -> None:
        """Forget a failed model; ``every_free`` also drops all that share its daily quota. [REH][PA]"""
        self.models[:] = [m for m in self.models if m != model and not (every_free and _is_free_entry(m, self.provider))]


async def _force_answer(
    client: Any,
    model: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    extra_body: dict[str, Any],
    deadline: float,
    ctx: ToolContext | None = None,
) -> str | None:
    """One tool-free retry to make an indecisive model commit. [REH]

    Tools are withheld entirely (not merely tool_choice="none") so the model
    cannot answer with another call, and the nudge caps the length so the reply
    cannot become another wall of deliberation. Gets at least a minimal budget
    even if the loop deadline has passed, so a gathered-tools turn still answers.

    With tools withheld, nemotron often writes the next call as text anyway.
    Given ``ctx``, that call is run once and the answer retried with its result,
    rather than discarding every result gathered so far. [REH]
    """
    attempt = [*messages, {"role": "system", "content": FORCE_ANSWER_DIRECTIVE}]
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": attempt,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if extra_body:
        kwargs["extra_body"] = extra_body
    try:
        response = await _bounded_create(client, kwargs, deadline, floor=LADDER_MIN_BUDGET_S)
    except TimeoutError:
        logger.warning("tools.force_answer_timeout")
        return None
    except Exception as exc:  # [REH]  # noqa: BLE001
        logger.warning("tools.force_answer_failed error=%s", exc)
        return None

    content, reasoning = _extract(response)
    written = find_textual_calls(content, ALLOWED_TOOL_NAMES) if ctx is not None else []
    content = strip_textual_calls(content)
    if content and not _is_unusable(content) and not _is_reasoning_leak(content, reasoning):
        logger.info("tools.force_answer_ok chars=%d", len(content))
        return _without_invented_links(content, messages)
    if written:
        logger.info("tools.force_answer_textual_calls names=%s", [c.name for c in written])
        results = await run_textual_calls(written, ctx)
        gathered = [*messages, {"role": "system", "content": f"MORE TOOL RESULTS:\n{results}"}, {"role": "system", "content": FINAL_ANSWER_DIRECTIVE}]
        return await _force_answer(client, model, gathered, max_tokens, extra_body, deadline)
    logger.warning("tools.force_answer_still_deliberating")
    return None


async def _conclude(
    client: Any,
    models: list[str],
    messages: list[dict[str, Any]],
    max_tokens: int,
    extra_body: dict[str, Any],
    deadline: float,
    ctx: ToolContext,
) -> str | None:
    """Force an answer, moving to the next model when one keeps deliberating. [REH]

    The gathered tool results stay in ``messages``, so a model that insists on
    another search does not cost the research already done.
    """
    for index, candidate in enumerate(models):
        if index:
            ambient = remaining_seconds()
            if ambient is not None and ambient - DISPATCH_RESERVE_S < LADDER_MIN_BUDGET_S:
                break
            logger.info("tools.force_answer_next_model model=%s", candidate)
        answer = await _force_answer(client, candidate, messages, max_tokens, extra_body, deadline, ctx)
        if answer:
            return answer
    return None


async def run_tool_conversation(
    *,
    prompt: str,
    ctx: ToolContext,
    system_prompt: str | None = None,
    context: str | None = None,
    memories: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> str | None:
    """Run the model with tools available, resolving calls until it answers.

    Returns the final assistant text, or None if tools could not be used and
    the caller should fall back to the ordinary text flow. [REH]
    """
    from bot.config import load_config

    config = cfg if cfg is not None else load_config()
    if not config.get("TOOLS_ENABLED", False):
        return None

    max_iterations = int(config.get("TOOLS_MAX_ITERATIONS", DEFAULT_MAX_ITERATIONS))
    timeout_s = float(config.get("TOOLS_TIMEOUT_S", DEFAULT_TIMEOUT_S))
    call_cap = float(config.get("TOOLS_CALL_TIMEOUT_S") or os.getenv("TOOLS_CALL_TIMEOUT_S") or DEFAULT_CALL_TIMEOUT_S)
    hedge_after = float(config.get("TOOLS_HEDGE_AFTER_S") or os.getenv("TOOLS_HEDGE_AFTER_S") or DEFAULT_HEDGE_AFTER_S)
    scout_s = float(config.get("TOOLS_SCOUT_TIMEOUT_S") or os.getenv("TOOLS_SCOUT_TIMEOUT_S") or DEFAULT_SCOUT_TIMEOUT_S)
    deadline = time.monotonic() + timeout_s

    try:
        client, model = _client_for(config, timeout_s)
    except Exception as exc:  # [REH]  # noqa: BLE001
        logger.warning("tools.client_failed error=%s", exc)
        return None
    if not model:
        logger.warning("tools.no_model_configured")
        return None
    client = _routing_client(client, config, timeout_s)

    persona = system_prompt or _default_system_prompt(config)
    clock = await asked_time(prompt, ctx)
    messages = _build_messages(prompt, persona, context, clock, memories)
    base_size = _transcript_size(messages)
    max_tokens = config.get("MAX_RESPONSE_TOKENS", 1000)
    extra_body = _reasoning_extra_body(config)
    request: dict[str, Any] = {
        "messages": messages,
        "tools": get_registry().schemas(),
        "tool_choice": "auto",
        "max_tokens": max_tokens,
        "stream": False,
    }
    if extra_body:
        request["extra_body"] = extra_body

    models = _model_candidates(config, model)
    if not models:
        logger.info("tools.no_usable_model reason=openrouter_free_quota")
        return None
    candidates = _Candidates(client, models, _provider_of(config), deadline, call_cap, hedge_after)
    refusal_retried = False
    for iteration in range(max_iterations):
        if time.monotonic() >= deadline:
            logger.warning("tools.deadline_exceeded iteration=%d", iteration)
            return None
        reply = candidates.reply(request, iteration)
        if iteration == 0 and scout_s > 0 and not clock and (nims := candidates.nim_rungs(models)):
            reply = lookup_or_reply(scout(candidates.scout_call, nims, prompt, context, home_now(persona), scout_s), reply)
        response = await reply
        if response is None or not models:
            return None
        model = models[0]

        tool_calls = _tool_calls_of(response)
        if not tool_calls:
            content, reasoning = _extract(response)
            written = find_textual_calls(content, ALLOWED_TOOL_NAMES)
            if written:
                # Model wrote the call as text instead of using the API. Run it. [REH]
                logger.info("tools.textual_calls iteration=%d names=%s", iteration, [c.name for c in written])
                tool_calls = _synthetic_calls(written, iteration)
        if not tool_calls:
            content = strip_textual_calls(content)
            if _is_unusable(content):
                content = ""  # sanitiser replaced a leaked deliberation: treat as no answer
            if content and not _is_reasoning_leak(content, reasoning):
                if is_refusal(content) and len(models) > 1 and not refusal_retried and time.monotonic() < deadline:
                    # Free models disagree on what to refuse; give the next one a go
                    # before posting a canned/over-cautious decline. One retry only. [REH]
                    refusal_retried = True
                    logger.info("tools.refusal_retry model=%s next=%s reply=%r", model, models[1], content[:80])
                    models.pop(0)
                    continue
                logger.info("tools.answered iterations=%d", iteration)
                return _without_invented_links(content, messages)
            # Either empty, or the provider echoed the chain of thought as the
            # answer. Both mean "deliberated, never concluded". An empty reply is
            # often a silent refusal (nemotron-3.5-lightning does this on edgy
            # banter), so a different model gets the first go. [REH]
            if not content and len(models) > 1 and not refusal_retried and time.monotonic() < deadline:
                refusal_retried = True
                logger.info("tools.empty_retry model=%s next=%s", model, models[1])
                models.pop(0)
                continue
            # Otherwise ask once more with tools withheld so it must commit. [REH]
            logger.info(
                "tools.no_conclusion iteration=%d leak=%s",
                iteration,
                bool(content),
            )
            return await _conclude(client, [model, *(m for m in models if m != model)], messages, max_tokens, extra_body, deadline, ctx)

        messages.append(_assistant_turn(tool_calls))
        messages.extend(await _run_tool_calls(tool_calls, ctx))

        if _transcript_size(messages) - base_size > MAX_TOOL_OUTPUT_CHARS:
            # Enough gathered; answer from it rather than dropping the research. [REH]
            logger.info("tools.tool_output_budget_reached iteration=%d", iteration)
            return await _conclude(client, [model, *(m for m in models if m != model)], messages, max_tokens, extra_body, deadline, ctx)

    logger.info("tools.max_iterations_reached max=%d; forcing an answer", max_iterations)
    return await _conclude(client, [model, *(m for m in models if m != model)], messages, max_tokens, extra_body, deadline, ctx)


async def answer_from_context(*, prompt: str, context: str, cfg: dict[str, Any] | None = None) -> str | None:
    """Persona reply to ``prompt`` from ``context`` with tools withheld. [CA][REH]

    For results the bot already gathered in code (e.g. the AI-image detector):
    the model only phrases them, and cannot call the tool again (which would cost
    another detector run). Tries the tool-loop model list in order; None when
    every model fails, so the caller can fall back to a plain message.
    """
    from bot.config import load_config

    config = cfg if cfg is not None else load_config()
    timeout_s = float(config.get("TOOLS_TIMEOUT_S", DEFAULT_TIMEOUT_S))
    deadline = time.monotonic() + timeout_s
    try:
        client, model = _client_for(config, timeout_s)
    except Exception as exc:  # [REH]  # noqa: BLE001
        logger.warning("tools.answer_from_context.client_failed error=%s", exc)
        return None
    client = _routing_client(client, config, timeout_s)
    messages = _build_messages(prompt, _default_system_prompt(config), context)
    max_tokens = config.get("MAX_RESPONSE_TOKENS", 1000)
    extra_body = _reasoning_extra_body(config)
    for candidate in _model_candidates(config, model) if model else []:
        answer = await _force_answer(client, candidate, messages, max_tokens, extra_body, deadline)
        if answer and not is_refusal(answer):
            return answer
    return None
