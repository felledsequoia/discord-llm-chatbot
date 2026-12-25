"""Account-wide OpenRouter free-tier daily quota tracking. [REH][PA]

OpenRouter caps every ``:free`` model with ONE shared per-account daily quota
(429 ``free-models-per-day...``, ``limit_source=openrouter_free_tier_daily``).
Once that quota is spent, every other ``:free`` rung returns the same 429 until
the reset, so walking them only adds latency before the real fallback (NVIDIA
NIM). This module records the reset time from the first such 429 so the ladders
and the tool loop skip ``:free`` rungs straight to non-OpenRouter providers.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import UTC, datetime

logger = logging.getLogger(__name__)

# OpenRouter's own pick among the free models that are up, one that sees when there is a picture.
# The built-in default: a name that cannot go stale (every ":free" one written here had). [CMV]
FREE_ROUTER = "openrouter/free"

_QUOTA_MARKERS = ("free-models-per-day", "openrouter_free_tier_daily")
# Upper bound on a parsed reset time; a bogus header must not bench free rungs for days.
_MAX_BENCH_S = 26 * 3600.0
_SECONDS_PER_DAY = 86400.0
_RESET_RE = re.compile(r"x-ratelimit-reset['\"]?\s*[:=]\s*['\"]?(\d{10,13})", re.IGNORECASE)

_benched_until = 0.0


def is_free_model(provider: str | None, model: str | None) -> bool:
    """True for an OpenRouter rung that costs nothing: the only kind the daily quota covers."""
    return str(provider or "").strip().lower() == "openrouter" and is_free_name(model)


def is_free_name(model: str | None) -> bool:
    name = str(model or "").strip().lower()
    return name.endswith(":free") or name == FREE_ROUTER


def is_quota_error(error: BaseException | str) -> bool:
    """Is this the account-wide free-model daily quota 429 (not a per-model blip)?"""
    text = str(error).lower()
    return "429" in text and any(marker in text for marker in _QUOTA_MARKERS)


def _reset_epoch(error: BaseException | str, now: float) -> float:
    """Reset time from X-RateLimit-Reset (ms or s); next UTC midnight if absent or implausible."""
    match = _RESET_RE.search(str(error))
    if match:
        raw = int(match.group(1))
        reset = raw / 1000.0 if raw > 10**12 else float(raw)
        if now < reset <= now + _MAX_BENCH_S:
            return reset
    return (now // _SECONDS_PER_DAY + 1) * _SECONDS_PER_DAY


def note_quota_exhausted(error: BaseException | str) -> float:
    """Bench every OpenRouter ``:free`` rung until the quota resets; return the reset epoch."""
    global _benched_until
    now = time.time()
    reset = _reset_epoch(error, now)
    if reset > _benched_until:
        _benched_until = reset
        logger.warning(
            "openrouter.free_quota_exhausted bench_free_rungs_until=%s remaining_s=%.0f",
            datetime.fromtimestamp(reset, UTC).isoformat(timespec="seconds"),
            reset - now,
        )
    return _benched_until


def remaining_s() -> float:
    """Seconds left on the free-quota bench (0 when free rungs are usable)."""
    return max(0.0, _benched_until - time.time())


def is_benched(provider: str | None, model: str | None) -> bool:
    """Should this rung be skipped because the free daily quota is spent?"""
    return is_free_model(provider, model) and remaining_s() > 0


def reset() -> None:
    """Clear the bench (tests, or a manual operator reset)."""
    global _benched_until
    _benched_until = 0.0
