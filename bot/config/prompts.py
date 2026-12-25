"""System prompt loading from files."""

import os
import re
from datetime import UTC, datetime, tzinfo
from functools import lru_cache
from pathlib import Path

from bot.utils.logging import get_logger

logger = get_logger(__name__)

# Placeholders a prompt file may use; filled at request time, not load time,
# because prompts are cached for the life of the process. [CMV]
DATE_PLACEHOLDER = "{current_date}"
TIME_PLACEHOLDER = "{current_time_utc}"
# The clock of one place: {current_date:America/New_York}, {current_time:America/New_York}.
# A persona that lives somewhere needs it: free models convert time zones wrong, and
# every evening in New York the UTC date is already tomorrow's. [IV]
_ZONED_RE = re.compile(r"\{current_(date|time):([\w+/-]{1,64})\}")


@lru_cache(maxsize=16)
def _zone(name: str) -> tzinfo:
    """The named zone, or UTC (with one warning) when the prompt file misspells it. [REH]"""
    from bot.reminders.timezones import load_zone

    try:
        return load_zone(name)
    except (ValueError, OSError):
        logger.warning("prompt.unknown_timezone name=%s using=UTC", name)
        return UTC


def _date(when: datetime) -> str:
    return when.strftime("%A %Y-%m-%d").lower()


def render_prompt_vars(text: str, now: datetime | None = None) -> str:
    """Fill date/time placeholders in a system prompt. Any other braces are left alone."""
    if not text or "{current_" not in text:
        return text
    now = now or datetime.now(UTC)

    def zoned(match: re.Match[str]) -> str:
        local = now.astimezone(_zone(match[2]))
        return _date(local) if match[1] == "date" else local.strftime("%-I:%M %p").lower()

    text = text.replace(DATE_PLACEHOLDER, _date(now)).replace(TIME_PLACEHOLDER, now.strftime("%H:%M"))
    return _ZONED_RE.sub(zoned, text)


def home_now(text: str | None, now: datetime | None = None) -> datetime:
    """Now in the zone of the prompt's own clock (UTC if it names none), so other text agrees on the day. [IV]"""
    zoned = _ZONED_RE.search(text or "")
    return (now or datetime.now(UTC)).astimezone(_zone(zoned[2]) if zoned else UTC)


def load_system_prompts() -> dict[str, str]:
    """Loads system prompts from files specified in .env and returns them as a dictionary.

    Supports non-breaking synonyms:
    - TEXT_PROMPT_PATH = PROMPT_FILE
    - VL_PROMPT_PATH   = VL_PROMPT_FILE
    """
    prompts = {}
    try:
        prompt_file = os.getenv("TEXT_PROMPT_PATH") or os.getenv("PROMPT_FILE", "prompts/prompt-yoroi-super-chill.txt")
        vl_prompt_file = os.getenv("VL_PROMPT_PATH") or os.getenv("VL_PROMPT_FILE", "prompts/vl-prompt.txt")

        prompts["text_prompt"] = Path(prompt_file).read_text()
        prompts["vl_prompt"] = Path(vl_prompt_file).read_text()

        logger.info(f"[OK] Loaded system prompts: {list(prompts.keys())}")
        return prompts
    except FileNotFoundError as e:
        logger.warning(f"[WARNING] Prompt file not found at {e.filename}; using minimal fallback prompts for startup.")
        prompts.setdefault("text_prompt", "You are a helpful assistant.")
        prompts.setdefault("vl_prompt", "Describe the image succinctly.")
        return prompts
