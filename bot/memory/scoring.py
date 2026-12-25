"""Scoring for curated long-term memory: closeness in meaning, age, and both combined."""

from __future__ import annotations

import asyncio
import functools
import math
import os
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from bot.rag.embedding_interface import EmbeddingInterface

MODEL_READS_CHARS = 2000  # the model stops after 256 tokens; a pasted page would only cost time


@functools.lru_cache(maxsize=1)
def _embedder() -> EmbeddingInterface:
    """The local word model. Made on first use: hardly any reply needs it, and its library takes half a second to load. [PA]"""
    from bot.rag.embedding_interface import create_embedding_model

    kind = os.getenv("RAG_EMBEDDING_MODEL_TYPE", "sentence-transformers")
    model = create_embedding_model(kind, model_name=os.getenv("RAG_EMBEDDING_MODEL_NAME", "sentence-transformers/all-MiniLM-L6-v2"))
    if model is None:
        msg = f"No embedding model for RAG_EMBEDDING_MODEL_TYPE={kind}"
        raise RuntimeError(msg)
    return model


async def closeness(query: str, texts: Sequence[str]) -> list[float]:
    """How close each text is to the query in meaning, from 0 to 1 (cosine).

    The model keeps the vectors of texts it has read, so a second search only reads the query. [PA]
    """
    model = await asyncio.to_thread(_embedder)
    asked, *known = await asyncio.gather(*(model.encode_single(text[:MODEL_READS_CHARS]) for text in (query, *texts)))
    return [max(0.0, min(1.0, float(vector @ asked))) for vector in known]


def has_words(text: str, words: str) -> bool:
    """Whether the words stand in the text as typed: "cat" is in "a cat called Biscuit", not in "education"."""
    words = words.strip()
    if not words or len(words) > len(text):
        return False
    return re.search(rf"(?<!\w){re.escape(words)}(?!\w)", text, re.IGNORECASE) is not None


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        value = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except (ValueError, AttributeError, TypeError):
        return None


def recency_score(
    created_at: str | None,
    last_accessed_at: str | None = None,
    expires_at: str | None = None,
    now: datetime | None = None,
) -> float:
    """Return a 0..1 recency score with a light preference for recent access."""
    now = now or datetime.now(UTC)
    anchor = _parse_dt(last_accessed_at) or _parse_dt(created_at) or now
    age_days = max((now - anchor).total_seconds() / 86400.0, 0.0)

    # Exponential decay with a gentle half-life; temporary memories fall off faster.
    score = math.exp(-age_days / 90.0)

    exp = _parse_dt(expires_at)
    if exp is not None:
        remaining_days = (exp - now).total_seconds() / 86400.0
        if remaining_days <= 0:
            return 0.0
        score *= min(1.0, remaining_days / 14.0)

    return max(0.0, min(1.0, score))


def combined_score(
    semantic_score: float,
    importance: float,
    created_at: str | None,
    last_accessed_at: str | None = None,
    expires_at: str | None = None,
    now: datetime | None = None,
    scope_boost: float = 0.0,
) -> float:
    """Combine semantic, importance, and recency into a single rank score."""
    sem = max(0.0, min(1.0, float(semantic_score)))
    imp = max(0.0, min(1.0, float(importance)))
    rec = recency_score(created_at, last_accessed_at=last_accessed_at, expires_at=expires_at, now=now)

    final_score = sem * 0.65 + imp * 0.20 + rec * 0.15 + max(0.0, scope_boost)
    return max(0.0, min(1.0, final_score))
