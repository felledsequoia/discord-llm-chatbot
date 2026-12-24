"""Search helpers for the raw server archive."""

from __future__ import annotations

import re


def normalize_query(query: str) -> str:
    tokens = re.findall(r"[\w@#:/.-]+", query or "")
    return " ".join(tokens).strip()


def fts_match_query(normalized: str) -> str:
    """FTS5 query for messages containing every word.

    Words are quoted because ``-``, ``.``, ``:``, ``/`` and ``AND`` are FTS5 syntax: unquoted,
    "knicks-trade" or a link raises an error instead of searching.
    """
    return " ".join(f'"{word}"' for word in normalized.split())


def sanitize_snippet(text: str, *, limit: int = 180) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        return "[empty]"
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)] + "…"
