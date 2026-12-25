"""Persona text shaping: lowercase and line-break collapsing that leave code, URLs and Discord tokens intact."""

import os
import re

# Spans whose case carries meaning and must survive untouched [IV]:
# fenced code, inline code, URLs, and Discord tokens (<@id>, <#id>, <:Emoji:id>, <t:...>).
_PROTECTED_RE = re.compile(
    r"```.*?(?:```|\Z)"  # fenced code block, also one that the token limit cut short
    r"|`[^`\n]+`"  # inline code
    r"|https?://\S+"  # bare URL
    r"|<[@#:a!t][^>\s]*>",  # Discord mention / channel / emoji / timestamp token
    re.DOTALL,
)


def lowercase_outside_protected(text: str) -> str:
    """Lowercase ``text`` everywhere except code, URLs, and Discord tokens."""
    if not text:
        return text
    parts: list[str] = []
    last = 0
    for match in _PROTECTED_RE.finditer(text):
        parts.append(text[last : match.start()].lower())
        parts.append(match.group(0))
        last = match.end()
    parts.append(text[last:].lower())
    return "".join(parts)


_FENCE_RE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
# A line that starts a list item or numbered step keeps its own line. [IV]
_LIST_LINE_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_NEWLINES_RE = re.compile(r"[ \t]*\n[\s]*")


def _collapse_prose(chunk: str) -> str:
    """Join lines with a space, except before a list item, which keeps one newline."""

    def join(match: re.Match[str]) -> str:
        rest = chunk[match.end() :]
        return "\n" if _LIST_LINE_RE.match(rest) else " "

    return _NEWLINES_RE.sub(join, chunk)


def collapse_line_breaks_outside_code(text: str) -> str:
    """Make a reply one chat paragraph: line breaks become spaces outside fenced code; lists keep their lines."""
    if not text or "\n" not in text:
        return text
    segments: list[str] = []
    last = 0
    for match in _FENCE_RE.finditer(text):
        segments.append(_collapse_prose(text[last : match.start()]).strip())
        segments.append(match.group(0))
        last = match.end()
    segments.append(_collapse_prose(text[last:]).strip())
    # A code block sits on its own lines; prose around it joins with one newline.
    return "\n".join(seg for seg in segments if seg)


# How far back from the limit a sentence end is looked for. [CMV]
_SENTENCE_SEARCH_CHARS = 300


def cut_at_sentence(text: str, max_chars: int) -> str:
    """At most ``max_chars`` of the text, up to the end of a sentence or else a word. 0 = no limit."""
    text = text.strip()
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    kept = text[:max_chars]
    sentence = max(kept.rfind(mark, max(0, max_chars - _SENTENCE_SEARCH_CHARS)) for mark in ".!?") + 1
    return kept[: sentence or max(kept.rfind(" "), 0) or max_chars].rstrip() + "…"


def _flag(name: str) -> bool:
    """Env flag read per call so .env hot-reload applies at once. Default on. [CMV]"""
    from bot.config._base import _parse_bool_str

    return _parse_bool_str(os.getenv(name), True)


def shape_reply(text: str) -> str:
    """Apply the persona text rules to a model reply: no prompt leaks, lowercase, one paragraph.

    Every path that sends model text to users goes through this (brain_infer and
    the tool loop), so the rules can't be skipped by a different code path.
    Controlled by FORCE_LOWERCASE_REPLIES, COLLAPSE_REPLY_LINE_BREAKS and TEXT_FINAL_MAX_CHARS.
    """
    if not text:
        return text
    from bot.config._base import _safe_int
    from bot.core.prompt_leak import guard_prompt_leak

    text = guard_prompt_leak(text)
    if _flag("FORCE_LOWERCASE_REPLIES"):
        text = lowercase_outside_protected(text)
    if _flag("COLLAPSE_REPLY_LINE_BREAKS"):
        text = collapse_line_breaks_outside_code(text)
    return cut_at_sentence(text, _safe_int(os.getenv("TEXT_FINAL_MAX_CHARS"), "0", "TEXT_FINAL_MAX_CHARS"))
