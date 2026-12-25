"""Syndication handler for Twitter/X content to VL flow integration."""

import contextlib
import logging
import os
import tempfile
from typing import Any

from bot.modality import ImageRef
from bot.utils.file_utils import download_robust_image

from .extract import extract_text_and_images_from_syndication

log = logging.getLogger(__name__)

# Guidelines injected into VL prompts to ensure consistent, compact, factual image descriptions
# that ignore non-content UI chrome and engagement metrics.
VL_PROMPT_GUIDELINES = (
    "describe only the actual picture. ignore ui chrome, cookie/login banners, overlays, "
    "timestamps, watermarks, likes/retweets/views and other page furniture. be factual and "
    "concise. include any visible text in quotes exactly as seen; skip illegible text. don't "
    "speculate—if unclear, say 'unclear'."
)

# Bounded concurrency for VL image processing [PA][RM]
# Configurable via env `VL_CONCURRENCY_LIMIT` (optional; default 4)
try:
    VL_CONCURRENCY_LIMIT: int = int(os.getenv("VL_CONCURRENCY_LIMIT", "4"))
except Exception:  # noqa: BLE001
    VL_CONCURRENCY_LIMIT = 4


def _without_pictures(text: str, why: str) -> str:
    """The post's own words still answer most questions, so a failed picture must not take them away. [REH]"""
    return f"{text}\n\n(Got this post, but {why}.)" if text else f"Got this post, but {why}."


async def handle_twitter_syndication_to_vl(
    tweet_json: dict[str, Any],
    url: str,
    unified_vl_pipeline_func,
    prompt_guidelines: str | None = None,
    timeout_s: float | None = None,
    reply_style: str = "ack+thoughts",
) -> str:
    """Handle Twitter/X link to VL flow using syndication data and unified 1-hop pipeline.

    Args:
        tweet_json: Syndication JSON data from Twitter/X
        url: Original tweet URL for context
        unified_vl_pipeline_func: Function that handles unified VL→Text pipeline (no midstream sends)
        prompt_guidelines: Optional override for VL prompt guidelines; if None, uses default VL_PROMPT_GUIDELINES.
        timeout_s: Optional per-image timeout (seconds). If None, uses env `VL_IMAGE_TIMEOUT_S` or defaults to 12s.
        reply_style: Reply formatting style - "ack+thoughts", "summarize", or "verbatim+thoughts"

    Returns:
        Single final response from unified pipeline (no preview sends)

    """
    data = extract_text_and_images_from_syndication(tweet_json)

    text = data.get("text", "").strip()
    image_urls = data.get("image_urls", [])
    source = data.get("source", "unknown")
    had_card = bool(data.get("had_card", False))
    # Optional debug instrumentation
    try:
        debug_pick = os.getenv("SYND_DEBUG_MEDIA_PICK", "0").lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
    except Exception:  # noqa: BLE001
        debug_pick = False
    if debug_pick:
        try:
            preview = ", ".join(image_urls[:2]) if image_urls else "(none)"
            log.info(
                "SYND_MEDIA_PICK | source=%s count=%d preview=%s card_present=%s",
                source,
                len(image_urls),
                preview[:360],
                str(had_card).lower(),
            )
            if had_card and source != "card":
                log.info("SYND_MEDIA_PICK | ignored_card_due_to_native=true")
        except Exception as exc:  # noqa: BLE001
            log.debug(f"SYND_MEDIA_PICK logging failed: {exc}")

    if not image_urls:
        # No images - return text-only or fallback
        log.info("No images found via syndication; returning text only")
        return text or "No content or images available."

    # Use unified VL→Text pipeline (no midstream sends, enforces 1 out)
    try:
        # Keep X/Twitter syndication VL bounded so one tweet cannot exceed media item budget.
        # Default to 1 image for deterministic latency; allow opt-in via env.
        try:
            global_vl_max = int(os.getenv("VL_MAX_IMAGES", "4"))
        except Exception:  # noqa: BLE001
            global_vl_max = 4
        try:
            x_vl_max = int(os.getenv("X_SYNDICATION_VL_MAX_IMAGES", "1"))
        except Exception:  # noqa: BLE001
            x_vl_max = 1
        if global_vl_max <= 0:
            global_vl_max = 4
        if x_vl_max <= 0:
            x_vl_max = 1

        max_images = max(1, min(global_vl_max, x_vl_max))
        limited_urls = image_urls[:max_images]
        if len(image_urls) > len(limited_urls):
            with contextlib.suppress(Exception):
                log.info(
                    "x.syndication.vl.cap images_in=%d images_used=%d",
                    len(image_urls),
                    len(limited_urls),
                )

        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for number, image_url in enumerate(limited_urls):
                path = os.path.join(folder, f"{number}.jpg")
                if await download_robust_image(ImageRef(url=image_url), path):
                    paths.append(path)
            if not paths:
                return _without_pictures(text, "its pictures could not be loaded")
            result = await unified_vl_pipeline_func(paths, text, "Tweet analysis")  # the tweet's text as caption

        # Extract content from BotAction if that's what's returned
        return result.content if hasattr(result, "content") else str(result)

    except Exception as e:
        log.exception(f"Unified VL pipeline failed for syndication: {e}")
        return _without_pictures(text, "its pictures could not be looked at")
