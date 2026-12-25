"""Enhanced retry system with provider/model fallback ladder and circuit breaker.
Implements per-item wall-clock budget and configurable timeouts.
"""

import asyncio
import logging
import os
import random
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from . import openrouter_quota
from .config import get_vl_model_ladder, load_config

logger = logging.getLogger(__name__)


class ProviderStatus(Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    CIRCUIT_OPEN = "circuit_open"


# Hardcoded set of models known to support image input [CMV][REH]
# Models not in this set will be filtered from the vision ladder.
# This prevents 404 "no endpoints support image input" errors.
_IMAGE_CAPABLE_MODELS: frozenset[str] = frozenset(
    {
        # Kimi VL models
        "moonshotai/kimi-vl-a3b-thinking:free",
        "moonshotai/kimi-vl-a3b:free",
        # Qwen VL models
        "qwen/qwen2.5-vl-32b-instruct:free",
        "qwen/qwen2.5-vl-72b-instruct:free",
        "qwen/qwen2-vl-7b-instruct:free",
        "qwen/qwen-vl-plus:free",
        "qwen/qwen-vl-max:free",
        # Google Gemini/Gemma VL models
        "google/gemini-2.0-flash-thinking-exp:free",
        "google/gemini-2.0-flash-exp:free",
        "google/gemini-pro-vision:free",
        "google/gemma-3-27b-it:free",
        # Meta Llama VL models
        "meta-llama/llama-3.2-11b-vision-instruct:free",
        "meta-llama/llama-3.2-90b-vision-instruct:free",
        # OpenAI models (native API)
        "gpt-4-vision-preview",
        "gpt-4o",
        "gpt-4o-mini",
        # Anthropic Claude models (native API)
        "claude-3-opus-20240229",
        "claude-3-sonnet-20240229",
        "claude-3-haiku-20240307",
        "claude-3-5-sonnet-20241022",
        # Other VL models
        "pixtral-12b-2409",
        "pixtral-large-2411",
    },
)


def _is_image_capable_model(model: str) -> bool:
    """Check if a model is known to support image input [REH][IV]."""
    if not model:
        return False
    model_lower = model.lower().strip()
    # Check exact match first
    if model_lower in _IMAGE_CAPABLE_MODELS:
        return True
    # Check without :free suffix
    base_model = model_lower.rsplit(":free", 1)[0]
    if base_model in _IMAGE_CAPABLE_MODELS:
        return True
    # Check by keyword patterns (heuristic for new models)
    vl_keywords = ("vision", "-vl-", "/vl-", "vl:", "pixtral", "gemini")
    return any(kw in model_lower for kw in vl_keywords)


# Default per-attempt timeout for auto-discovered vision rungs (seconds). [CMV]
DISCOVERED_VISION_TIMEOUT_S = 20.0


def _parse_timeout_list(timeouts_env: str | None) -> list[float]:
    """Parse a comma-separated timeout list, tolerating junk. [IV]"""
    if not timeouts_env:
        return []
    try:
        return [float(t.strip()) for t in timeouts_env.split(",") if t.strip()]
    except (ValueError, AttributeError):
        return []


def _discovered_vision_ladder(timeouts_env: str | None) -> list["ProviderConfig"]:
    """Build vision ProviderConfigs from the OpenRouter free-model discovery cache. [REH]

    Returns [] when discovery is disabled, unavailable, or has no cached result,
    in which case the caller falls back to the env/default ladder.
    """
    try:
        from bot.vision.free_model_discovery import get_cached_free_vision_models
    except ImportError:  # discovery module optional at import time
        return []
    try:
        models = get_cached_free_vision_models()
    except (OSError, ValueError, AttributeError) as exc:
        logger.warning("vision.ladder.discovery_read_failed error=%s", exc)
        return []
    if not models:
        return []

    timeouts = _parse_timeout_list(timeouts_env)
    ladder: list[ProviderConfig] = []
    for idx, model in enumerate(models):
        if idx < len(timeouts):
            timeout = timeouts[idx]
        elif timeouts:
            timeout = timeouts[-1]
        else:
            timeout = DISCOVERED_VISION_TIMEOUT_S
        ladder.append(ProviderConfig("openrouter", model, timeout=timeout, max_attempts=1))
    return ladder


# Longer than any real read (slowest of 42 on live: 47.5 s). A wide screenshot takes Cloudflare
# 15-31 s; 20 s cut it off and then benched the only model that worked. Nobody waits longer for
# it: the next model is asked after LADDER_HEDGE_AFTER_S. [CMV][REH]
CLOUDFLARE_VISION_TIMEOUT_S = 60.0


def _with_cloudflare_vision(ladder: list["ProviderConfig"], config: dict[str, Any]) -> list["ProviderConfig"]:
    """Put Cloudflare's free vision model first when its keys are set. [REH][PA]

    2026-12-18..25 NVIDIA answered every picture with 503 "content safety screening
    is temporarily unavailable" while OpenRouter's shared free Google quota was full:
    all rungs down, pictures unread for a week. Cloudflare hosts the same gemma-4-26b
    on a quota of our own: ~4s and ~13 of the 10,000 free daily neurons per picture.

    Left alone when auto-discovery is off (then the env ladder is exact) or when the
    env ladder already places a "cloudflare|..." rung.
    """
    model = str(config.get("CLOUDFLARE_VISION_MODEL") or "").strip()
    if model.lower() in ("", "0", "off", "none", "false") or any(pc.name == "cloudflare" for pc in ladder):
        return ladder
    if not (config.get("CLOUDFLARE_ACCOUNT_ID") and config.get("CLOUDFLARE_API_TOKEN")):
        return ladder
    try:
        from bot.vision.free_model_discovery import is_enabled
    except ImportError:  # package half-imported at start-up; refresh_from_env() runs again later
        return ladder
    if not is_enabled():
        return ladder
    return [ProviderConfig("cloudflare", model, timeout=CLOUDFLARE_VISION_TIMEOUT_S), *ladder]


# Default per-attempt timeout for auto-discovered text rungs (seconds). [CMV]
DISCOVERED_TEXT_TIMEOUT_S = 25.0


def _discovered_text_ladder(timeouts_env: str | None) -> list["ProviderConfig"]:
    """Build text ProviderConfigs from the OpenRouter free-model discovery cache. [REH]

    Returns [] when discovery is disabled, unavailable, or has no cached result,
    in which case the caller falls back to the env/default ladder.
    """
    try:
        from bot.vision.free_text_discovery import get_cached_free_text_models
    except ImportError:  # discovery module optional at import time
        return []
    try:
        models = get_cached_free_text_models()
    except (OSError, ValueError, AttributeError) as exc:
        logger.warning("text.ladder.discovery_read_failed error=%s", exc)
        return []
    if not models:
        return []

    # "reasoning"-flavored free models are documented as unreliable content
    # emitters in this codebase (see _reasoning_exclude_extra_body docstring:
    # they leak/collapse chain-of-thought into content). Observed in practice:
    # a "nano"-class reasoning model given a long scraped article "thought"
    # for ~600 tokens then emitted a throwaway generic reply, well under its
    # max_tokens budget -- not a budget problem, a model-quality problem.
    # Sink them to the back of the auto-discovered block instead of letting
    # them lead the ladder, so a sturdier non-reasoning free model is tried
    # first; reasoning rungs remain available as fallbacks. [REH][PA]
    non_reasoning = [m for m in models if "reasoning" not in m.lower()]
    reasoning = [m for m in models if "reasoning" in m.lower()]
    ordered_models = non_reasoning + reasoning

    timeouts = _parse_timeout_list(timeouts_env)
    ladder: list[ProviderConfig] = []
    for idx, model in enumerate(ordered_models):
        if idx < len(timeouts):
            timeout = timeouts[idx]
        elif timeouts:
            timeout = timeouts[-1]
        else:
            timeout = DISCOVERED_TEXT_TIMEOUT_S
        ladder.append(ProviderConfig("openrouter", model, timeout=timeout, max_attempts=1))
    return ladder


# Providers whose models are billed per-token by an external account. Rungs from
# these providers must carry OpenRouter's ``:free`` variant suffix to be allowed
# into the vision ladder while auto-discovery is active. Local/self-hosted
# providers (ollama, internal) cost nothing and are always allowed. NVIDIA NIM
# (integrate.api.nvidia.com) is not here: its API catalog is free and only
# rate-limited, and it is the off-OpenRouter fallback once the shared free
# daily quota is spent. Nor is Cloudflare: its free plan refuses once the daily
# neurons are gone, it does not bill. [SFT][CMV]
_BILLABLE_PROVIDERS: frozenset[str] = frozenset({"openrouter", "openai", "novita", "together"})
_ENV_ALLOW_PAID_VISION = "VISION_ALLOW_PAID_FALLBACK"


def _paid_vision_fallback_allowed() -> bool:
    """Whether billable (non-``:free``) models may sit in the vision ladder."""
    return os.getenv(_ENV_ALLOW_PAID_VISION, "0").strip().lower() in ("1", "true", "yes", "on")


def _is_free_rung(provider: "ProviderConfig") -> bool:
    """True when this rung cannot cost the user money. [SFT]"""
    if provider.name.strip().lower() not in _BILLABLE_PROVIDERS:
        return True  # ollama / internal / local providers
    return provider.model.strip().lower().endswith(":free")


def _drop_quarantined(ladder: list["ProviderConfig"]) -> list["ProviderConfig"]:
    """Remove rungs a liveness probe proved dead (404 no-endpoints, 403, ...). [REH]"""
    try:
        from bot.vision.free_model_probe import load_quarantine

        banned = load_quarantine()
    except (ImportError, OSError, ValueError):
        return ladder
    if not banned:
        return ladder
    kept = [pc for pc in ladder if pc.model not in banned]
    dropped = [pc.model for pc in ladder if pc.model in banned]
    if dropped:
        logger.info("vision.ladder.quarantined_models_dropped=%s", dropped)
    return kept


def _enforce_free_only(ladder: list["ProviderConfig"]) -> list["ProviderConfig"]:
    """Drop billable rungs unless the user explicitly opted into paid fallbacks."""
    if _paid_vision_fallback_allowed():
        return ladder
    kept: list[ProviderConfig] = []
    dropped: list[str] = []
    for pc in ladder:
        if _is_free_rung(pc):
            kept.append(pc)
        else:
            dropped.append(f"{pc.name}|{pc.model}")
    if dropped:
        logger.warning(
            "vision.ladder.paid_models_dropped=%s (set %s=1 to allow)",
            dropped,
            _ENV_ALLOW_PAID_VISION,
        )
    return kept


@dataclass
class ProviderConfig:
    """Configuration for a provider/model combination."""

    name: str
    model: str
    timeout: float = 8.0  # Faster per-attempt timeout
    max_attempts: int = 2  # Reduce attempts for speed
    base_delay: float = 1.0  # Much faster base delay
    max_delay: float = 8.0  # Reduce max delay significantly
    exponential_base: float = 1.5  # Less aggressive backoff
    jitter: bool = True


def _default_circuit_cooldown_s() -> float:
    """Breaker cooldown (seconds), env-tunable via CIRCUIT_COOLDOWN_S. [CMV]

    Was hardcoded to 2.0s, which made the breaker decorative: a provider whose
    attempts time out at 45s would "cool down" long before the ladder even
    finished its next pass, so every message re-paid the full timeout. 60s means
    a provider that just burned its attempts is skipped by the immediately
    following requests, and the near-expiry probe window still lets it back in
    without a thundering herd.
    """
    try:
        return max(0.0, float(os.getenv("CIRCUIT_COOLDOWN_S", "60")))
    except (ValueError, TypeError):
        return 60.0


def _timeout_cooldown_s() -> float:
    """Bench for a model that hung for a whole attempt window. Env: TIMEOUT_COOLDOWN_S. [CMV]

    Hangs come in bursts: 13 of 18 live tool-loop timeouts hit within 15 min of the
    previous one, and every message in between paid the full wait again.
    """
    try:
        return max(0.0, float(os.getenv("TIMEOUT_COOLDOWN_S", "600")))
    except (ValueError, TypeError):
        return 600.0


def _timeout_skips_provider_retry() -> bool:
    """Whether a timeout ends this provider's attempts. Env: LADDER_TIMEOUT_SKIPS_RETRY. [CMV]

    A timeout has already spent the provider's whole attempt window (45s on the
    text ladder). Retrying the same model on the same route is the least likely
    of all remaining options to answer, yet it costs another full window out of
    the shared per-item budget — budget that untried rungs never get. Default on;
    set to 0 to restore the old retry-the-hung-model behaviour.
    """
    return os.getenv("LADDER_TIMEOUT_SKIPS_RETRY", "1").strip().lower() not in ("0", "false", "no")


def ladder_hedge_after_s() -> float:
    """Seconds without an answer before the next model is asked too. Env: LADDER_HEDGE_AFTER_S. [CMV]

    The first text model answers nine of ten times within 8 s. Without this, a model that hangs
    keeps its window of 20 to 60 s to itself.
    """
    try:
        return max(0.0, float(os.getenv("LADDER_HEDGE_AFTER_S", "8")))
    except (ValueError, TypeError):
        return 8.0


def _rate_limit_skips_provider_retry() -> bool:
    """Whether a 429 rate limit ends this provider's attempts. Env: LADDER_RATELIMIT_SKIPS_RETRY. [CMV]

    A rate limit means the provider has explicitly said "too many requests" — the
    model is saturated. Retrying the same saturated model just burns budget waiting
    for its window to reset, while untried rungs sit idle. Default on; set to 0 to
    restore the old retry-the-same-model-on-429 behaviour.
    """
    return os.getenv("LADDER_RATELIMIT_SKIPS_RETRY", "1").strip().lower() not in ("0", "false", "no")


# Provider replies that mean "this model/route is gone", not "try again later". [CMV][REH]
# A retired model answers in ~50ms, so it never trips the timeout-based breaker:
# without this list the ladder re-discovers the same corpse on every single
# message until someone edits the .env, and each dead rung it walks is budget
# the live rungs below never get.
_DEAD_MODEL_MARKERS: tuple[str, ...] = (
    "no endpoints found",
    "no endpoints that support",
    "end of life",
    "no longer available",
    "no longer supported",
    "has been deprecated",
    "decommissioned",
    "unavailable for free",  # OpenRouter: ":free" slug retired, paid slug remains
    "model not found",
    "unknown model",
    "invalid model",
    # NVIDIA: "Function '<id>': Not found for account '<id>'". It withdrew the model
    # behind the name (nemotron-3-ultra on 2026-12-23) and still lists the name.
    "not found for account",
)


_LONGEST_DEAD_MODEL_BENCH_S = 86400.0


def is_dead_model_error(error: Exception | str) -> bool:
    """Is this error a permanently retired/unknown model rather than a blip? [REH]

    Deliberately narrow: bare status codes are not enough (a 404 can come from a
    mistyped route that a retry would still hit, a 410 without a reason phrase is
    ambiguous), so each marker names an upstream phrase that only appears when the
    model itself is gone.
    """
    text = error if isinstance(error, str) else f"{type(error).__name__}: {error}"
    low = text.lower()
    if any(marker in low for marker in _DEAD_MODEL_MARKERS):
        return True
    # HTTP 410 Gone: the upstream is explicit that this route will not return.
    return "410" in low and "gone" in low


def _dead_model_cooldown_s() -> float:
    """First bench of a retired model, see ``bench_gone``. Env: DEAD_MODEL_COOLDOWN_S. [CMV]

    Legacy alias ``OPENROUTER_DEAD_MODEL_COOLDOWN_S`` still honoured — the rule
    now applies to every provider (NVIDIA retires models too), not just OpenRouter.
    """
    raw = os.getenv("DEAD_MODEL_COOLDOWN_S") or os.getenv("OPENROUTER_DEAD_MODEL_COOLDOWN_S") or "1800"
    try:
        return max(0.0, float(raw))
    except (ValueError, TypeError):
        return 1800.0


# Re-discovery kick: when a vision rung reports "this model is gone", refresh the
# free-model catalogue immediately instead of waiting for the next periodic tick,
# so a delisted VL model self-heals within one message rather than hours. [REH]
_ENV_REDISCOVERY_MIN_INTERVAL = "VISION_DISCOVERY_KICK_MIN_INTERVAL_S"
DEFAULT_REDISCOVERY_MIN_INTERVAL_S = 600.0
_last_rediscovery_kick: dict[str, float] = {}
_rediscovery_tasks: set[asyncio.Task] = set()


def _rediscovery_min_interval_s() -> float:
    try:
        return max(0.0, float(os.getenv(_ENV_REDISCOVERY_MIN_INTERVAL, DEFAULT_REDISCOVERY_MIN_INTERVAL_S)))
    except (ValueError, TypeError):
        return DEFAULT_REDISCOVERY_MIN_INTERVAL_S


def _schedule_vision_rediscovery(modality: str) -> None:
    """Debounced, fire-and-forget refresh of the free model ladder. [REH][RM]

    Handles both ``vision`` (VL models) and ``text`` (text models) ladders.
    """
    global _last_rediscovery_kick

    if modality not in ("vision", "text"):
        return
    now = time.time()
    last_kick = _last_rediscovery_kick.get(modality, 0.0)
    if (now - last_kick) < _rediscovery_min_interval_s():
        return
    try:
        if modality == "vision":
            from bot.vision.free_model_discovery import is_enabled, refresh_and_apply
        else:
            from bot.vision.free_text_discovery import is_enabled, refresh_and_apply
    except ImportError:
        return
    if not is_enabled():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _last_rediscovery_kick[modality] = now
    task = loop.create_task(refresh_and_apply(force=True), name=f"{modality}_rediscovery_kick")
    _rediscovery_tasks.add(task)
    task.add_done_callback(_rediscovery_tasks.discard)
    logger.info(f"{modality}.discovery.kick reason=dead_model")


@dataclass
class CircuitBreakerState:
    """Circuit breaker state for a provider."""

    status: ProviderStatus = ProviderStatus.HEALTHY
    failure_count: int = 0
    last_failure_time: float = 0.0
    cooldown_duration: float = field(default_factory=_default_circuit_cooldown_s)
    failure_threshold: int = 2  # Trigger circuit breaker faster
    times_gone: int = 0  # how often in a row the provider said that it withdrew the model


@dataclass
class RetryResult:
    """Result of a retry operation."""

    success: bool
    result: Any = None
    error: Exception | None = None
    attempts: int = 0
    total_time: float = 0.0
    provider_used: str | None = None
    fallback_occurred: bool = False


@dataclass
class _Request:
    """One request on its way down the ladder: what all its walkers share."""

    modality: str
    ask: Callable[[ProviderConfig], Callable[[], Any]]
    budget: float
    start_time: float
    rungs: deque[ProviderConfig]
    answered: bool = False
    total_attempts: int = 0
    fallback_occurred: bool = False
    last_exception: Exception | None = None
    last_provider_key: str | None = None
    budget_exhausted: bool = False
    quota_skipped: int = 0
    rejected_keys: set[str] = field(default_factory=set)  # providers that refused our key


# asyncio keeps only weak references to tasks, so a call nobody waits for is held here. [RM]
_late_walkers: set[asyncio.Task[Any]] = set()


class EnhancedRetryManager:
    """Enhanced retry manager with provider fallback and circuit breaker."""

    def __init__(self) -> None:
        self.circuit_breakers: dict[str, CircuitBreakerState] = {}
        self.provider_configs: dict[str, list[ProviderConfig]] = {}
        self._load_default_configs()

    def _load_default_configs(self) -> None:
        """Load provider configurations from .env/config with sensible fallbacks."""
        config = load_config()

        def _parse_ladder(
            models_env: str | None,
            timeouts_env: str | None,
            default: list[ProviderConfig],
            max_attempts_env: str | None = None,
        ) -> list[ProviderConfig]:
            # models entries may be either "provider|model" or just "model" (defaults to openrouter)
            if not models_env:
                return default
            models = [m.strip() for m in models_env.split(",") if m.strip()]
            timeouts: list[float] = []
            seen_pairs: set[tuple[str, str]] = set()
            if timeouts_env:
                try:
                    timeouts = [float(t.strip()) for t in timeouts_env.split(",") if t.strip()]
                except (ValueError, AttributeError):
                    timeouts = []
            attempts: list[int] = []
            if max_attempts_env:
                try:
                    attempts = [max(1, int(t.strip())) for t in max_attempts_env.split(",") if t.strip()]
                except (ValueError, AttributeError):
                    attempts = []
            # Allow env overrides to inherit tuned defaults (timeout, attempts, backoff)
            # when the provider+model pair matches an entry in the default ladder. This
            # keeps TEXT_FALLBACK_MODELS aligned with default_text/default_vision even
            # when TEXT_FALLBACK_TIMEOUTS is omitted or partially specified.
            default_by_key: dict[tuple[str, str], ProviderConfig] = {(pc.name, pc.model): pc for pc in default}
            ladder: list[ProviderConfig] = []
            for idx, entry in enumerate(models):
                if "|" in entry:
                    provider, model = entry.split("|", 1)
                    provider = provider.strip() or "openrouter"
                    model = model.strip()
                else:
                    provider, model = "openrouter", entry

                pair = (provider, model)
                if pair in seen_pairs:
                    logger.warning(
                        "TEXT_FALLBACK_MODELS contains duplicate entry %s|%s; skipping repeat",
                        provider,
                        model,
                    )
                    continue
                seen_pairs.add(pair)

                base_cfg = default_by_key.get(pair)

                # Determine timeout priority: explicit env timeout → default ladder timeout
                # for this provider+model (if any) → legacy generic fallback (15/20s).
                if idx < len(timeouts):
                    timeout = timeouts[idx]
                elif base_cfg is not None:
                    timeout = base_cfg.timeout
                else:
                    timeout = 15.0 if provider == "openrouter" else 20.0

                if idx < len(attempts):
                    max_attempts = attempts[idx]
                elif len(attempts) == 1:
                    max_attempts = attempts[0]
                elif base_cfg is not None:
                    max_attempts = base_cfg.max_attempts
                else:
                    max_attempts = ProviderConfig(provider, model).max_attempts

                if base_cfg is not None:
                    # Preserve tuned retry/backoff parameters from the default ladder
                    ladder.append(
                        ProviderConfig(
                            provider,
                            model,
                            timeout=timeout,
                            max_attempts=max_attempts,
                            base_delay=base_cfg.base_delay,
                            max_delay=base_cfg.max_delay,
                            exponential_base=base_cfg.exponential_base,
                            jitter=base_cfg.jitter,
                        ),
                    )
                else:
                    ladder.append(ProviderConfig(provider, model, timeout=timeout, max_attempts=max_attempts))
            return ladder

        # Optimized defaults with faster timeouts [CMV]
        # Only include models that support image input (VL-capable)
        default_vision = [
            ProviderConfig("openrouter", "moonshotai/kimi-vl-a3b-thinking:free", timeout=6.0),
            ProviderConfig("openrouter", "openai/gpt-4o-mini", timeout=8.0),
        ]
        default_text = [
            # Working free models as of 2025-04 (old deepseek/gpt-oss delisted or 503)
            ProviderConfig(
                "openrouter",
                "inclusionai/ling-2.6-1t:free",
                timeout=25.0,
                max_attempts=2,
            ),
            ProviderConfig(
                "openrouter",
                "nvidia/nemotron-3-super-120b-a12b:free",
                timeout=30.0,
                max_attempts=1,
            ),
            ProviderConfig(
                "openrouter",
                "inclusionai/ling-2.6-flash:free",
                timeout=20.0,
                max_attempts=1,
            ),
            ProviderConfig(
                "openrouter",
                "google/gemma-3-27b-it:free",
                timeout=25.0,
                max_attempts=1,
            ),
        ]
        # Ollama as local fallback (only appended when OLLAMA_HOST is reachable)
        ollama_host = config.get("OLLAMA_HOST") or os.getenv("OLLAMA_HOST")
        ollama_model = config.get("OLLAMA_MODEL") or os.getenv("OLLAMA_MODEL", "llama3")
        if ollama_host:
            try:
                ollama_timeout = float(config.get("OLLAMA_TIMEOUT") or os.getenv("OLLAMA_TIMEOUT", "60.0"))
            except (ValueError, TypeError):
                ollama_timeout = 60.0
            default_text.append(ProviderConfig("ollama", ollama_model, timeout=ollama_timeout, max_attempts=1))
        # Media tasks (e.g., video/audio downloads) are not LLM calls; they often need longer timeouts
        # and fewer attempts. Use an internal single-step "provider" to reuse the retry harness.
        # Timeout policy:
        # - MEDIA_PROVIDER_TIMEOUT env, if set, wins (float seconds)
        # - Else derive from MEDIA_PER_ITEM_BUDGET (minus small margin) if present
        # - Else fallback to sensible default 100s
        # Read from config so hot-reloads via reload_env take effect [REH][PA]
        try:
            media_timeout_env = config.get("MEDIA_PROVIDER_TIMEOUT")
            if media_timeout_env is not None:
                media_timeout = float(media_timeout_env)
            else:
                budget_env = config.get("MEDIA_PER_ITEM_BUDGET")
                if budget_env is not None:
                    budget_val = float(budget_env)
                    # keep a 5s safety margin within the overall budget
                    media_timeout = max(30.0, budget_val - 5.0)
                else:
                    media_timeout = 100.0
        except (ValueError, TypeError, AttributeError):
            media_timeout = 100.0

        default_media = [
            ProviderConfig("internal", "media-handler", timeout=media_timeout, max_attempts=1),
        ]

        vision_models = os.getenv("VISION_FALLBACK_MODELS")
        vision_timeouts = os.getenv("VISION_FALLBACK_TIMEOUTS")
        text_models = os.getenv("TEXT_FALLBACK_MODELS")
        text_timeouts = os.getenv("TEXT_FALLBACK_TIMEOUTS")
        text_max_attempts = os.getenv("TEXT_FALLBACK_MAX_ATTEMPTS")

        # Determine whether the vision ladder comes from env (authoritative) or
        # defaults. Text has no such gate: discovery always leads, per the fix
        # above -- so no text_from_env flag is needed here.
        vision_from_env = bool(vision_models)

        vl_head = (config.get("VL_MODEL") or "").strip()

        def _ensure_head(ladder: list[ProviderConfig], head_model: str, default_timeout: float) -> list[ProviderConfig]:
            """Ensure head_model is at the front of the ladder without reordering the remainder.
            If head_model is absent, prepend it with default_timeout.
            """
            if not head_model:
                return ladder
            existing_idx = next((i for i, pc in enumerate(ladder) if pc.model == head_model), None)
            if existing_idx is not None:
                head_cfg = ladder[existing_idx]
                remainder = [pc for i, pc in enumerate(ladder) if i != existing_idx]
                return [head_cfg, *remainder]
            head_cfg = ProviderConfig("openrouter", head_model, timeout=default_timeout)
            return [head_cfg, *ladder]

        # Auto-discovered free image-capable models from OpenRouter take precedence over
        # the hand-maintained env ladder: free VL slugs get delisted without warning, and a
        # stale .env is exactly how vision goes dark for users. [REH]
        discovered_vision = _discovered_vision_ladder(vision_timeouts)

        # Vision ladder: env is authoritative; only apply capability filtering to defaults
        raw_vision_ladder = _parse_ladder(vision_models, vision_timeouts, default_vision)
        if discovered_vision:
            # Discovered models first, env/default ladder retained as a tail (dedup by model).
            seen_models = {pc.model for pc in discovered_vision}
            tail = [pc for pc in raw_vision_ladder if pc.model not in seen_models]
            merged = [*discovered_vision, *tail]
            # Only honour VL_MODEL as head if discovery still lists it as alive.
            if vl_head and vl_head in seen_models:
                merged = _ensure_head(merged, vl_head, merged[0].timeout)
            filtered_vision = _drop_quarantined(_enforce_free_only(merged)) or discovered_vision
            logger.info(
                "vision.ladder.auto_discovered models=%s",
                [pc.model for pc in filtered_vision],
            )
        elif vision_from_env:
            # Do not drop or reorder env-provided models; only warn if suspected non-image
            possible_non_image = [pc.model for pc in raw_vision_ladder if not _is_image_capable_model(pc.model)]
            if possible_non_image:
                logger.warning(
                    "vision.ladder.possible_non_image_models=%s (env_authoritative)",
                    possible_non_image,
                )
            head_timeout = raw_vision_ladder[0].timeout if raw_vision_ladder else default_vision[0].timeout
            filtered_vision = _ensure_head(raw_vision_ladder, vl_head, head_timeout)
        else:
            # Defaults are curated; keep ordering without filtering to preserve fallbacks used in tests
            filtered_vision = raw_vision_ladder

        self.provider_configs["vision"] = filtered_vision

        # Text ladder: env is authoritative; preserve exact order from TEXT_FALLBACK_MODELS.
        # Do not prepend OPENAI_TEXT_MODEL when env ladder is provided, because stale
        # model slugs can cause repeated 404/no-endpoints stalls before real fallbacks.
        raw_text_ladder = _parse_ladder(text_models, text_timeouts, default_text, text_max_attempts)

        # Auto-discovered free text models lead the ladder, env/default kept as a
        # deduped tail -- mirrors the vision ladder self-healing exactly (see
        # discovered_vision above). Previously this only applied when no env
        # ladder was configured at all, which meant TEXT_FALLBACK_MODELS being
        # set (the common case) silently disabled self-healing forever: the
        # discovery cache would refresh but never reach the live ladder. [CA][REH]
        discovered_text = _discovered_text_ladder(text_timeouts)
        if discovered_text:
            seen_models = {pc.model for pc in discovered_text}
            tail = [pc for pc in raw_text_ladder if pc.model not in seen_models]
            filtered_text = [*discovered_text, *tail]
            logger.info(
                "text.ladder.auto_discovered models=%s",
                [pc.model for pc in filtered_text],
            )
        else:
            filtered_text = raw_text_ladder

        self.provider_configs["text"] = filtered_text
        # Media ladder can be overridden via env; if not provided, use defaults above
        media_models = os.getenv("MEDIA_FALLBACK_MODELS")
        media_timeouts = os.getenv("MEDIA_FALLBACK_TIMEOUTS")
        self.provider_configs["media"] = _parse_ladder(media_models, media_timeouts, default_media)

        self._apply_vl_override(vision_from_env=vision_from_env or bool(discovered_vision))
        # Keep a concise vision ladder for predictable fallbacks in tests
        if not self.provider_configs.get("vision"):
            self.provider_configs["vision"] = default_vision[:2]
        self.provider_configs["vision"] = _with_cloudflare_vision(self.provider_configs["vision"], config)

        # Log parsed ladders
        try:
            v = ", ".join([f"{pc.name}|{pc.model}(t={pc.timeout}s,a={pc.max_attempts})" for pc in self.provider_configs["vision"]])
            t = ", ".join([f"{pc.name}|{pc.model}(t={pc.timeout}s,a={pc.max_attempts})" for pc in self.provider_configs["text"]])
            m = ", ".join([f"{pc.name}|{pc.model}(t={pc.timeout}s,a={pc.max_attempts})" for pc in self.provider_configs["media"]])
            logger.info(f"🔧 Fallback ladders loaded → vision: [{v}] | text: [{t}] | media: [{m}]")
        except (AttributeError, TypeError, ValueError) as e:
            logger.debug(f"Failed to log fallback ladders: {e}")

    def _apply_vl_override(self, vision_from_env: bool = False) -> None:
        """Ensure the configured VL ladder head (VL_MODEL) is reflected in the vision provider order.
        If vision ladder came from env, respect env order and do not reorder/filter.
        """
        if vision_from_env:
            return
        try:
            override_entries = get_vl_model_ladder()
        except (ImportError, AttributeError, TypeError, ValueError):
            override_entries = []

        if not override_entries:
            return

        vision_providers = self.provider_configs.get("vision", [])
        if not vision_providers and not override_entries:
            return

        # Helper to parse optional provider prefix (provider|model)
        def _parse_entry(entry: str) -> tuple[str, str]:
            if "|" in entry:
                provider, model = entry.split("|", 1)
                return (provider.strip() or "openrouter", model.strip())
            return "openrouter", entry.strip()

        base_by_model: dict[str, ProviderConfig] = {provider.model: provider for provider in vision_providers}
        ordered: list[ProviderConfig] = []
        seen_models: set[str] = set()

        for idx, raw_entry in enumerate(override_entries):
            provider_name, model_name = _parse_entry(raw_entry)
            if not model_name or model_name in seen_models:
                continue

            existing = base_by_model.get(model_name)
            if existing:
                ordered.append(existing)
            else:
                # Derive timeout from existing ladder when possible, otherwise fallback to sane defaults
                if idx < len(vision_providers):
                    timeout = vision_providers[idx].timeout
                elif vision_providers:
                    timeout = vision_providers[-1].timeout
                else:
                    timeout = 8.0 + (idx * 2.0)
                ordered.append(
                    ProviderConfig(
                        provider_name,
                        model_name,
                        timeout=timeout,
                    ),
                )
            seen_models.add(model_name)

        for provider in vision_providers:
            if provider.model not in seen_models:
                ordered.append(provider)
                seen_models.add(provider.model)

        if ordered:
            self.provider_configs["vision"] = ordered

    def refresh_from_env(self) -> dict[str, list[str]]:
        """Rebuild provider ladders from the current environment while preserving breaker state."""
        old_breakers = dict(self.circuit_breakers)
        self._load_default_configs()

        new_breakers: dict[str, CircuitBreakerState] = {}
        all_provider_keys: set[str] = set()
        for providers in self.provider_configs.values():
            for provider in providers:
                key = f"{provider.name}:{provider.model}"
                all_provider_keys.add(key)
                if key in old_breakers:
                    new_breakers[key] = old_breakers[key]
                else:
                    new_breakers[key] = CircuitBreakerState()

        self.circuit_breakers = new_breakers

        summary: dict[str, list[str]] = {}
        for modality, providers in self.provider_configs.items():
            summary[modality] = [provider.model for provider in providers]

        return summary

    def _get_circuit_breaker(self, provider_key: str) -> CircuitBreakerState:
        """Get or create circuit breaker for provider."""
        if provider_key not in self.circuit_breakers:
            self.circuit_breakers[provider_key] = CircuitBreakerState()
        return self.circuit_breakers[provider_key]

    def _ensure_probe_when_all_circuits_open(self, providers: list[ProviderConfig]) -> None:
        """Guarantee at least one attempt when EVERY provider's circuit is open. [REH]

        With a meaningful cooldown (60s), a burst that opens all breakers would
        otherwise make every request inside the window fail instantly with
        "0 attempts / All providers exhausted" — the bot goes mute. Instead,
        half-open the provider whose cooldown expires soonest: it gets exactly
        one probe attempt per request, and reopens immediately on failure
        (failure_count is left one below the threshold).
        """
        keys = [f"{pc.name}:{pc.model}" for pc in providers]
        if not keys or any(self._is_provider_available(k) for k in keys):
            return
        now = time.time()

        def _cooldown_remaining(key: str) -> float:
            breaker = self._get_circuit_breaker(key)
            return max(0.0, float(breaker.cooldown_duration or 0.0) - (now - breaker.last_failure_time))

        probe_key = min(keys, key=_cooldown_remaining)
        breaker = self._get_circuit_breaker(probe_key)
        breaker.status = ProviderStatus.DEGRADED
        breaker.failure_count = max(0, breaker.failure_threshold - 1)
        logger.warning(f"⚡ All circuits open — half-open probe on {probe_key} (remaining was {_cooldown_remaining(probe_key):.1f}s)")

    def _is_provider_available(self, provider_key: str) -> bool:
        """Check if provider is available (circuit breaker check)."""
        breaker = self._get_circuit_breaker(provider_key)

        if breaker.status == ProviderStatus.CIRCUIT_OPEN:
            # Check if cooldown period has passed
            now = time.time()
            elapsed = now - breaker.last_failure_time
            cooldown = max(0.0, float(breaker.cooldown_duration or 0.0))
            remaining = cooldown - elapsed
            if remaining <= 0:
                breaker.status = ProviderStatus.DEGRADED
                breaker.failure_count = 0
                # A long bench (hang, retired model) applies once, not to later blips.
                breaker.cooldown_duration = _default_circuit_cooldown_s()
                logger.info(f"🔄 Circuit breaker reset for {provider_key}")
                return True

            # Near-expiry probe window: avoid "0 attempts / all providers exhausted"
            # when retries happen just before cooldown elapses (common under 429 bursts).
            # Long cooldowns (e.g., dead 404 models) remain protected.
            try:
                probe_window_s = float(os.getenv("CIRCUIT_PROBE_WINDOW_S", "0.5"))
            except (ValueError, TypeError):
                probe_window_s = 0.5
            if probe_window_s > 0 and remaining <= probe_window_s:
                breaker.status = ProviderStatus.DEGRADED
                # Keep it one failure away from reopening if the probe fails.
                breaker.failure_count = max(0, breaker.failure_threshold - 1)
                logger.info(f"🔄 Circuit probe window reached for {provider_key} (remaining={remaining:.2f}s)")
                return True
            return False

        return True

    def _record_success(self, provider_key: str) -> None:
        """Record successful operation for provider."""
        breaker = self._get_circuit_breaker(provider_key)
        breaker.status = ProviderStatus.HEALTHY
        breaker.failure_count = 0
        breaker.times_gone = 0

    def _record_failure(self, provider_key: str) -> None:
        """Record failed operation for provider."""
        breaker = self._get_circuit_breaker(provider_key)
        breaker.failure_count += 1
        breaker.last_failure_time = time.time()

        if breaker.failure_count >= breaker.failure_threshold:
            breaker.status = ProviderStatus.CIRCUIT_OPEN
            logger.warning(f"⚡ Circuit breaker opened for {provider_key} (failures: {breaker.failure_count})")

    def bench_after_timeout(self, provider_key: str) -> None:
        """Open the circuit on the first full-window timeout. [PA][REH]

        One hang already cost a user the whole window; waiting for a second one to
        confirm it costs the next user the same again.
        """
        seconds = self._bench(provider_key, _timeout_cooldown_s())
        logger.warning(f"⚡ Benching {provider_key} for {seconds:.0f}s after a timeout")

    def bench_gone(self, provider_key: str, error: Exception) -> None:
        """Open the circuit of a model its provider withdrew. [REH][PA]

        Without this every request asks it again, until someone edits the .env. Each time it is still gone the bench
        doubles, up to a day: one such answer took 0.85 s of a 6.6 s reply.
        """
        breaker = self._get_circuit_breaker(provider_key)
        first = max(60.0, _dead_model_cooldown_s())
        seconds = self._bench(provider_key, max(first, min(first * 2**breaker.times_gone, _LONGEST_DEAD_MODEL_BENCH_S)))
        breaker.times_gone += 1
        logger.warning(f"⛔ Model retired/unavailable, benching {provider_key} for {seconds:.0f}s: {type(error).__name__}: {error}")

    def _bench(self, provider_key: str, at_least_s: float) -> float:
        """Skip this model from now on, whatever its failure count was. Returns for how long."""
        breaker = self._get_circuit_breaker(provider_key)
        breaker.failure_count = max(breaker.failure_count + 1, breaker.failure_threshold)
        breaker.last_failure_time = time.time()
        breaker.cooldown_duration = max(float(breaker.cooldown_duration or 0.0), at_least_s)
        breaker.status = ProviderStatus.CIRCUIT_OPEN
        return breaker.cooldown_duration

    def is_benched(self, provider_key: str) -> bool:
        """True while this provider's circuit is open."""
        return not self._is_provider_available(provider_key)

    def _is_timeout_error(self, error: Exception) -> bool:
        """Did this attempt fail by exhausting its time window (vs failing fast)?

        Covers the normalized ``TimeoutError`` raised above, plus transport-level
        timeouts that arrive as their own types (``httpx.ReadTimeout``,
        ``openai.APITimeoutError``). A fast 429/5xx is NOT a timeout: it costs
        ~0.1s, so retrying it in place is cheap and often works. [PA]
        """
        if isinstance(error, (asyncio.TimeoutError, TimeoutError)):
            return True
        if "timeout" in type(error).__name__.lower():
            return True
        # The OpenAI backend re-raises its own timeouts as APIError("Request timeout after ...").
        text = str(error).lower()
        return "timed out" in text or "request timeout" in text

    def _is_rate_limit_error(self, error: Exception) -> bool:
        """Did this attempt fail with a 429 rate limit? [CMV]

        Matches explicit 429 status codes, "rate limit" / "too many requests"
        phrasing, and OpenRouter embedded provider errors that carry a 429.
        """
        text = f"{type(error).__name__}: {error}".lower()
        return "429" in text or "rate limit" in text or "too many requests" in text

    def _is_retryable_error(self, error: Exception) -> bool:
        """Check if error is retryable."""
        error_str = str(error).lower()
        error_type = type(error).__name__.lower()

        retryable_patterns = [
            "502",
            "503",
            "504",
            "500",
            "429",  # HTTP server errors and rate limits
            "bad gateway",
            "service unavailable",
            "gateway timeout",
            "provider returned error",
            "provider error",
            "timeout",
            "connection",
            "network",
            "cancelled",
            "canceled",
            "rate limit",
            "too many requests",
            "client error",
            # Some OpenRouter/free-tier providers return HTTP 200 with no assistant
            # text. That provider attempt is unusable, but the request itself can
            # still succeed on a retry or fallback model, so keep laddering.
            # Keep every phrasing the backends raise in sync here — the VL path
            # says "empty completion", the text path "empty text response". [REH]
            "empty text response",
            "empty completion",
            "empty response",
            "response normalization failed",
        ]

        # Hard non-retryable: the model/route is permanently gone (404 no-endpoints,
        # 410 end-of-life, ":free" slug retired, unknown model, ...). [REH]
        if is_dead_model_error(error):
            return False
        if "404" in error_str and "no endpoint" in error_str and "openrouter" in error_str:
            return False
        # Hard non-retryable auth/authorization failures.
        # These are configuration/account issues, not transient provider blips.
        if ("401" in error_str or "403" in error_str) and any(
            pat in error_str
            for pat in (
                "authentication",
                "unauthorized",
                "forbidden",
                "user not found",
                "invalid api key",
                "bad api key",
            )
        ):
            return False
        if "authenticationerror" in error_type or "permission" in error_type:
            return False

        # Check both error message and error type name
        return any(pattern in error_str for pattern in retryable_patterns) or any(pattern in error_type for pattern in retryable_patterns)

    async def run_with_fallback(
        self,
        modality: str,
        coro_factory: Callable[[ProviderConfig], Callable[[], Any]],
        per_item_budget: float = 45.0,
        hedge_after: float = 0.0,
    ) -> RetryResult:
        """Run operation with provider fallback ladder and circuit breaker.

        Args:
            modality: Type of operation (vision, text, etc.)
            coro_factory: Factory function that takes ProviderConfig and returns coroutine
            per_item_budget: Maximum wall-clock time for this item
            hedge_after: Whenever this many seconds pass without an answer, the next model is
                asked too, and the first answer wins. 0 asks one model at a time. Only for work
                that may run twice at once.

        """
        start_time = time.time()
        providers = self.provider_configs.get(modality, [])

        if not providers:
            return RetryResult(
                success=False,
                error=ValueError(f"No providers configured for modality: {modality}"),
                total_time=time.time() - start_time,
            )

        self._ensure_probe_when_all_circuits_open(providers)
        request = _Request(modality, coro_factory, per_item_budget, start_time, deque(providers))
        answer = await (self._walk_staggered(request, hedge_after) if hedge_after > 0 else self._walk(request))
        return answer or self._gave_up(request)

    async def _walk_staggered(self, request: "_Request", every_s: float) -> RetryResult | None:
        """Walk the ladder, with one more walker whenever ``every_s`` pass without an answer.

        The walkers share the rungs, so no model is asked twice. A model that is still busy when
        another one answers is left to finish: that is how a hung one gets benched. [PA][REH]
        """
        walkers = {asyncio.create_task(self._walk(request))}
        try:
            while walkers:
                done, walkers = await asyncio.wait(walkers, timeout=every_s if request.rungs else None, return_when=asyncio.FIRST_COMPLETED)
                answer = next((walker.result() for walker in done if walker.result()), None)
                if answer:
                    request.answered = True
                    for late in walkers:
                        _late_walkers.add(late)
                        late.add_done_callback(_late_walkers.discard)
                    walkers = set()
                    return answer
                if not done:
                    logger.info(f"🐢 No {request.modality} answer from {request.last_provider_key} after {time.time() - request.start_time:.1f}s, asking the next model too")
                    request.fallback_occurred = True
                    walkers.add(asyncio.create_task(self._walk(request)))
            return None
        finally:
            for walker in walkers:
                walker.cancel()

    async def _walk(self, request: "_Request") -> RetryResult | None:
        """Ask one model after the other. None when none of them answered, or another walker was faster."""
        while request.rungs and not request.answered:
            provider_config = request.rungs.popleft()
            provider_key = f"{provider_config.name}:{provider_config.model}"
            has_next_provider = bool(request.rungs)

            # OpenRouter free daily quota is account-wide: once spent, every ":free"
            # rung 429s until reset, so go straight to non-free rungs. [REH][PA]
            if openrouter_quota.is_benched(provider_config.name, provider_config.model):
                if not request.quota_skipped:
                    logger.info(f"⚡ Skipping OpenRouter :free rungs (daily free quota spent, resets in {openrouter_quota.remaining_s():.0f}s)")
                request.quota_skipped += 1
                request.fallback_occurred = True
                continue

            if provider_config.name in request.rejected_keys:
                logger.info(f"⚡ Skipping {provider_key} (same rejected key)")
                continue

            # Check circuit breaker
            if not self._is_provider_available(provider_key):
                logger.info(f"⚡ Skipping {provider_key} (circuit open)")
                request.fallback_occurred = True
                continue

            # Check remaining budget
            elapsed = time.time() - request.start_time
            if elapsed >= request.budget:
                logger.warning(f"⏱️ Per-item budget ({request.budget}s) exceeded, aborting")
                break

            # Try this provider with retries
            provider_attempts = 0
            for attempt in range(provider_config.max_attempts):
                if request.answered:
                    return None
                # Check budget before each attempt
                elapsed = time.time() - request.start_time
                remaining_budget = request.budget - elapsed
                if remaining_budget <= 0:
                    logger.warning(f"⏱️ No budget remaining for attempt {attempt + 1}")
                    break

                # Use smaller of provider timeout and remaining budget
                attempt_timeout = min(provider_config.timeout, remaining_budget)
                attempt_started = time.monotonic()

                try:
                    request.total_attempts += 1
                    provider_attempts += 1

                    logger.info(f"🔄 Attempt {attempt + 1}/{provider_config.max_attempts} with {provider_key} (timeout: {attempt_timeout:.1f}s)")
                    request.last_provider_key = provider_key

                    # Create and run the coroutine with timeout
                    coro = request.ask(provider_config)()
                    result = await asyncio.wait_for(coro, timeout=attempt_timeout)

                    # Success!
                    self._record_success(provider_key)
                    total_time = time.time() - request.start_time
                    if request.answered:
                        logger.info(f"🐢 {provider_key} answered as well, after {total_time:.1f}s: too late, not used")
                        return None

                    logger.info(f"✅ Success with {provider_key} after {provider_attempts} attempts ({total_time:.2f}s)")

                    return RetryResult(
                        success=True,
                        result=result,
                        attempts=request.total_attempts,
                        total_time=total_time,
                        provider_used=provider_key,
                        fallback_occurred=request.fallback_occurred,
                    )

                except Exception as e:
                    # Preserve provider identity on all downstream error paths.
                    try:
                        if not getattr(e, "provider_key", None):
                            e.provider_key = provider_key
                    except (AttributeError, TypeError) as e2:
                        logger.debug(f"Failed to set provider_key on exception: {e2}")
                    # Normalize timeouts to a descriptive message [REH]
                    try:
                        if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
                            desc = f"LLM attempt timed out after {attempt_timeout:.1f}s for {provider_key}"
                            te = TimeoutError(desc)
                            try:
                                te.provider_key = provider_key
                                te.timeout_seconds = attempt_timeout
                            except (AttributeError, TypeError) as e2:
                                logger.debug(f"Failed to set timeout attributes: {e2}")
                            e = te
                    except (AttributeError, TypeError) as e2:
                        logger.debug(f"Timeout normalization failed: {e2}")
                    if openrouter_quota.is_free_model(provider_config.name, provider_config.model) and openrouter_quota.is_quota_error(e):
                        openrouter_quota.note_quota_exhausted(e)
                        logger.warning(f"⚠️ Attempt {attempt + 1} failed with {provider_key}: OpenRouter free daily quota spent; skipping remaining :free rungs")
                        request.last_exception = e
                        break
                    # Retired / unknown model: permanent, so bench the rung instead of
                    # re-walking it on every request until the .env is edited. [REH][PA]
                    if is_dead_model_error(e):
                        self.bench_gone(provider_key, e)
                        logger.debug(f"Dead-model detail for {provider_key}", exc_info=True)
                        # Self-heal: refresh the free catalogue right away.
                        _schedule_vision_rediscovery(request.modality)
                        request.last_exception = e
                        break
                    # A rejected key rules out every model behind that key, and only those:
                    # the other providers have keys of their own. [REH]
                    if not self._is_retryable_error(e):
                        msg_lower = f"{type(e).__name__}: {e}".lower()
                        if (
                            any(
                                pat in msg_lower
                                for pat in (
                                    "authentication",
                                    "unauthorized",
                                    "forbidden",
                                    "user not found",
                                    "invalid api key",
                                    "bad api key",
                                )
                            )
                            and ("401" in msg_lower or "403" in msg_lower)
                            and "502" not in msg_lower
                        ):
                            logger.error(f"❌ Authentication failure for {provider_key}; skipping its other models: {type(e).__name__}: {e}", exc_info=True)
                            request.rejected_keys.add(provider_config.name)
                            request.last_exception = e
                            break

                    logger.warning(f"⚠️ Attempt {attempt + 1} failed with {provider_key}: {type(e).__name__}: {e}")
                    # Keep track of the last exception so callers can inspect specifics (e.g., Retry-After)
                    request.last_exception = e

                    if not self._is_retryable_error(e):
                        # Handled routing decision, not a crash: this provider is
                        # done, but the ladder still falls through to the next one.
                        # WARNING (no traceback) keeps it from reading as fatal in
                        # the console; the traceback stays available at DEBUG. [REH]
                        logger.warning(f"⏭️ Non-retryable error, skipping remaining attempts for {provider_key}: {type(e).__name__}: {e}")
                        logger.debug(f"Non-retryable error detail for {provider_key}", exc_info=True)
                        break

                    # Record failure for circuit breaker. A full-window hang benches the
                    # rung at once; a window cut short by the budget proves nothing, and
                    # the last rung has no better replacement. [PA][REH]
                    hung = self._is_timeout_error(e) and time.monotonic() - attempt_started >= provider_config.timeout * 0.9
                    if has_next_provider and hung:
                        self.bench_after_timeout(provider_key)
                    else:
                        self._record_failure(provider_key)

                    # A timeout already consumed this provider's full attempt
                    # window out of the shared budget. Spending a second window on
                    # the same hung model starves every untried rung below it, so
                    # fall through instead. Below the others it only keeps the user
                    # waiting: on live no second window was ever answered. A model
                    # that is alone keeps its retries. [PA][REH]
                    others = has_next_provider or request.fallback_occurred
                    if others and attempt < provider_config.max_attempts - 1 and self._is_timeout_error(e) and _timeout_skips_provider_retry():
                        logger.warning(f"⏭️ Timeout on {provider_key} after {attempt_timeout:.1f}s; not asking it again")
                        break

                    # Same logic for rate limits: the provider said it's saturated,
                    # so don't wait for its window to reset when other models are
                    # sitting idle below. [PA][CMV]
                    if has_next_provider and attempt < provider_config.max_attempts - 1 and self._is_rate_limit_error(e) and _rate_limit_skips_provider_retry():
                        logger.warning(
                            f"⏭️ Rate limit (429) on {provider_key}; skipping its remaining attempts to leave budget for the next provider",
                        )
                        break

                    # Calculate delay for next attempt (if not last attempt)
                    if attempt < provider_config.max_attempts - 1:
                        use_retry_after = False
                        delay = min(
                            provider_config.base_delay * (provider_config.exponential_base**attempt),
                            provider_config.max_delay,
                        )

                        # Respect server-provided Retry-After hint if present on the exception [REH]
                        extra_note = ""
                        try:
                            retry_after_hint = getattr(e, "retry_after_seconds", None)
                            if retry_after_hint is not None:
                                ra = float(retry_after_hint)
                                if ra > 0:
                                    delay = ra  # Follow server hint exactly; budget check below
                                    use_retry_after = True
                                    extra_note = f" (Retry-After={ra:.2f}s)"
                        except (ValueError, TypeError):
                            use_retry_after = False

                        # Only apply jitter to backoff-based delays (not Retry-After)
                        if (not use_retry_after) and provider_config.jitter:
                            delay *= 0.8 + random.random() * 0.4  # nosec B311

                        # Check if we have budget for the delay
                        elapsed = time.time() - request.start_time
                        if elapsed + delay >= request.budget:
                            logger.warning(f"⏱️ No budget for {delay:.1f}s delay, skipping to next provider")
                            request.budget_exhausted = True
                            break

                        logger.info(f"⏳ Retrying in {delay:.2f}s...{extra_note}")
                        await asyncio.sleep(delay)

            if request.answered:
                return None
            # If we get here, all attempts for this provider failed
            request.fallback_occurred = True
            if has_next_provider:
                logger.warning(f"❌ All attempts failed for {provider_key}, trying next provider")
            else:
                logger.warning(f"❌ All attempts failed for {provider_key}, last provider in ladder")

        return None

    @staticmethod
    def _gave_up(request: "_Request") -> RetryResult:
        """What to report when every model failed, was skipped, or ran out of time."""
        last_exception = request.last_exception
        total_time = time.time() - request.start_time
        if request.budget_exhausted and (last_exception is None or "budget" not in str(last_exception).lower()):
            # Keep the real cause and the provider attribution. Synthesizing a
            # bare TimeoutError here dropped both, which is why callers logged
            # "last_provider=unknown" with no hint of what actually failed. [REH]
            prior = last_exception
            detail = f" (last error: {type(prior).__name__}: {prior})" if prior is not None else ""
            budget_err = TimeoutError(f"Per-item budget of {request.budget}s exceeded{detail}")
            prior_key = getattr(prior, "provider_key", None) if prior is not None else None
            if prior_key or request.last_provider_key:
                budget_err.provider_key = prior_key or request.last_provider_key
            budget_err.__cause__ = prior
            last_exception = budget_err
        if last_exception is None and request.quota_skipped:
            last_exception = RuntimeError(f"429 OpenRouter free-model daily quota spent; no non-free {request.modality} rung configured")
        return RetryResult(
            success=False,
            error=last_exception or Exception("All providers exhausted"),
            attempts=request.total_attempts,
            total_time=total_time,
            provider_used=(getattr(last_exception, "provider_key", None) if last_exception is not None else None) or request.last_provider_key,
            fallback_occurred=request.fallback_occurred,
        )


# Global instance
_retry_manager = EnhancedRetryManager()


def get_retry_manager() -> EnhancedRetryManager:
    """Get the global retry manager instance."""
    return _retry_manager
