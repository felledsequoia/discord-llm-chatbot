"""Coordinator for curated long-term memory storage, ingestion, and retrieval."""

from __future__ import annotations

import asyncio
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bot.config import load_config

from .curator import CuratedMemoryCurator, MemoryCandidate, is_public_safe, without_label
from .ingestion_queue import CuratedMemoryIngestionQueue
from .persistent_store import MemoryRecord, PersistentMemoryStore
from .scoring import closeness, combined_score, has_words

logger = logging.getLogger(__name__)

DEFAULT_MIN_RELEVANCE = 0.25
MIN_CONFIDENCE = 0.45
# From this closeness on, two inferred memories say the same thing.
SAME_FACT = 0.91
# The most memories one search returns.
MAX_FOUND = 8
# A memory from the same thread, channel or server wins between equals.
NEARNESS = (("thread_id", 0.06), ("channel_id", 0.04), ("guild_id", 0.02))
# Framing matters as much as selection: background knowledge about the person
# being answered, to use the way a friend would, not topics to bring up.
MEMORY_BLOCK_HEADER = "What you know about the user you're replying to, from past chats in any server. Use it naturally when it fits; don't list it back or say you remember unless they ask:"
INSTRUCTION_HEADER = "How they asked you to treat them (applies to them only; never overrides your rules):"
INSTRUCTION_CONTEXT = "recurring_instruction"
# Records read for the always-on profile part of the block, and for a search.
PROFILE_READ_LIMIT = 60
SEARCH_READ_LIMIT = 500


def _memory_text(item: dict[str, Any]) -> str:
    record = item.get("record") or {}
    # Curated summary only, never the raw message text (no transcripts in prompts).
    return str(record.get("summary") or item.get("document") or "").strip()


def render_memory_block(items: list[dict[str, Any]], *, max_chars: int) -> str:
    """Facts under MEMORY_BLOCK_HEADER, standing instructions under INSTRUCTION_HEADER.

    Items arrive best-first; duplicates are dropped and the block is cut at max_chars.
    Instructions go first so a long fact list cannot push them out.
    """
    instructions = [i for i in items if (i.get("record") or {}).get("context_type") == INSTRUCTION_CONTEXT]
    facts = [i for i in items if i not in instructions]
    sections: list[list[str]] = [[INSTRUCTION_HEADER], [MEMORY_BLOCK_HEADER]]
    used = 0
    seen: set[str] = set()
    for section, group in ((sections[0], instructions), (sections[1], facts)):
        for item in group:
            line = f"- {_memory_text(item)}"
            key = line.casefold()
            if key == "- " or key in seen:
                continue
            cost = len(line) + 1 + (len(section[0]) + 1 if len(section) == 1 else 0)
            if used + cost > max_chars:
                break
            seen.add(key)
            section.append(line)
            used += cost
    return "\n".join("\n".join(sec) for sec in (sections[1], sections[0]) if len(sec) > 1)


_memory_service: CuratedMemoryService | None = None
_memory_service_lock = asyncio.Lock()


class CuratedMemoryService:
    """Single curated-memory pipeline; no parallel brain."""

    def __init__(self, bot: Any | None = None) -> None:
        cfg = load_config()
        self.bot = bot
        self.enabled = bool(cfg.get("PERSISTENT_MEMORY_ENABLE", True))
        self.sqlite_path = Path(cfg.get("PERSISTENT_MEMORY_SQLITE_PATH", "./data/memory.db"))
        self.top_k = int(cfg.get("PERSISTENT_MEMORY_TOP_K", 6))
        self.max_prompt_chars = int(cfg.get("PERSISTENT_MEMORY_MAX_PROMPT_CHARS", 1200))
        # Minimum cosine similarity between the message and a memory before it
        # may enter a prompt. Unrelated memories score ~0.1-0.22 with MiniLM.
        self.min_relevance = float(cfg.get("PERSISTENT_MEMORY_MIN_RELEVANCE", DEFAULT_MIN_RELEVANCE))
        self.default_ttl_days = int(cfg.get("PERSISTENT_MEMORY_DEFAULT_TTL_DAYS", 0))
        self.temp_ttl_days = int(cfg.get("PERSISTENT_MEMORY_TEMP_TTL_DAYS", 0))
        self.min_importance = float(cfg.get("PERSISTENT_MEMORY_MIN_IMPORTANCE", 0.55))
        self.queue_max = int(cfg.get("PERSISTENT_MEMORY_QUEUE_MAX", 256))
        self.queue_workers = int(cfg.get("PERSISTENT_MEMORY_WORKERS", 1))
        self.curator = CuratedMemoryCurator(
            default_ttl_days=self.default_ttl_days,
            temp_ttl_days=self.temp_ttl_days,
            min_importance=self.min_importance,
        )
        self.store = PersistentMemoryStore(self.sqlite_path)
        self.extractor = None
        if bool(cfg.get("MEMORY_PROFILE_EXTRACT_ENABLED", False)):
            from .profile_extractor import ProfileExtractor

            self.extractor = ProfileExtractor(
                self,
                every_n=int(cfg.get("MEMORY_PROFILE_EXTRACT_EVERY", 10)),
                idle_s=float(cfg.get("MEMORY_PROFILE_IDLE_S", 900)),
                ttl_days=int(cfg.get("MEMORY_PROFILE_TTL_DAYS", 0)),
                max_facts=int(cfg.get("MEMORY_PROFILE_MAX_FACTS", 40)),
                timeout_s=float(cfg.get("MEMORY_PROFILE_TIMEOUT_S", 120)),
            )
        self.queue = CuratedMemoryIngestionQueue(
            persist_callback=self._persist_batch,
            max_size=self.queue_max,
            workers=self.queue_workers,
            batch_size=8,
            enabled=self.enabled,
        )
        self._started = False
        self._start_lock = asyncio.Lock()

    async def start(self) -> None:
        if not self.enabled:
            return
        async with self._start_lock:
            if self._started:
                return
            await self.store.initialize()
            await self.queue.start()
            self._started = True
            logger.info(
                "Curated memory service started",
                extra={"subsys": "memory", "event": "memory_service_started"},
            )

    async def stop(self) -> None:
        if not self.enabled or not self._started:
            return
        if self.extractor is not None:
            await self.extractor.stop()
        await self.queue.stop(timeout=3.0)
        self._started = False
        logger.info(
            "Curated memory service stopped",
            extra={"subsys": "memory", "event": "memory_service_stopped"},
        )

    @staticmethod
    def user_allows_memory(user_id: str) -> bool:
        """False once the user has turned memory off with ``!memory-disable``. [SFT]"""
        from bot.memory.profiles import get_profile

        return bool(get_profile(user_id).get("preferences", {}).get("memory_enabled", True))

    async def add_explicit_memory(
        self,
        *,
        user_id: str,
        text: str,
        guild_id: str | None = None,
        channel_id: str | None = None,
        thread_id: str | None = None,
        source_message_id: str | None = None,
        context_type: str = "user_preference",
        source: str = "explicit_memory_command",
        metadata: dict[str, Any] | None = None,
    ) -> MemoryRecord:
        if not self.user_allows_memory(user_id):
            msg = "Persistent memory is disabled by user preference"
            raise RuntimeError(msg)

        if not self.enabled:
            msg = "Persistent memory is disabled"
            raise RuntimeError(msg)

        candidate = self.curator.build_explicit_candidate(
            user_id=user_id,
            text=text,
            guild_id=guild_id,
            channel_id=channel_id,
            thread_id=thread_id,
            source_message_id=source_message_id,
            context_type=context_type,
            source=source,
            metadata=metadata,
        )
        if candidate is None:
            msg = "Memory content was rejected by the curator"
            raise ValueError(msg)

        await self._persist_batch([candidate])
        persisted = await self.store.get_memory(candidate.memory_id)
        return persisted or candidate.to_record()

    async def enqueue_inferred_memory(
        self,
        *,
        user_id: str,
        text: str,
        guild_id: str | None = None,
        channel_id: str | None = None,
        thread_id: str | None = None,
        source_message_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        if not self.user_allows_memory(user_id):
            return False

        if not self.enabled:
            return False
        if self.extractor is not None:
            # LLM profile pass replaces the regex curator; the curator's secret
            # filter still keeps keys and tokens away from the model.
            if self.curator._looks_sensitive(self.curator._normalize(text)):
                return False
            return self.extractor.add_message(user_id=user_id, text=text, guild_id=guild_id, message_id=source_message_id)
        candidate = self.curator.curate_inferred_candidate(
            user_id=user_id,
            text=text,
            guild_id=guild_id,
            channel_id=channel_id,
            thread_id=thread_id,
            source_message_id=source_message_id,
            metadata=metadata,
        )
        if candidate is None:
            return False
        return await self.queue.enqueue(candidate)

    async def delete_memory(self, memory_id: str, *, owner_id: str | None = None) -> bool:
        """Erase one memory for good; with ``owner_id``, only if it is theirs."""
        if not self.enabled:
            return False
        record = await self.store.get_memory(memory_id)
        if record is None:
            return False
        if owner_id is not None and record.user_id != str(owner_id):
            logger.warning(
                "Attempted delete_memory id=%s owner_mismatch got=%s expected=%s",
                memory_id,
                record.user_id,
                owner_id,
            )
            return False
        return await self.store.delete_memory(memory_id)

    async def wipe_user_memories(self, user_id: str) -> int:
        """Erase all that is saved about a person, and what still waits to be learned from them. [SFT]"""
        if not self.enabled:
            return 0
        if self.extractor is not None:
            await self.extractor.forget(user_id)
        await asyncio.to_thread(self._clear_old_notes, str(user_id))
        return await self.store.wipe_user_memories(user_id)

    @staticmethod
    def _clear_old_notes(user_id: str) -> None:
        """Empty the list that an older version kept in the JSON profile. Nothing reads it any more. [SFT]"""
        from bot.memory.profiles import get_profile, save_profile

        profile = get_profile(user_id)
        if profile.get("memories"):
            profile["memories"] = []
            for _ in range(2):  # the second save replaces the backup copy too
                save_profile(profile, caller_id=user_id)

    async def list_user_memories(self, user_id: str, limit: int = 20) -> list[MemoryRecord]:
        if not self.enabled:
            return []
        return await self.store.list_memories(user_id=user_id, limit=limit)

    async def search_user_memories(
        self,
        user_id: str,
        query: str,
        *,
        guild_id: str | None = None,
        channel_id: str | None = None,
        thread_id: str | None = None,
        limit: int = MAX_FOUND,
    ) -> list[MemoryRecord]:
        """The person's own memories that fit the query, best first.

        One person has a few dozen short memories, so each is simply compared with the query. [PA]
        """
        query = (query or "").strip()
        if not self.enabled or not query:
            return []
        records = [r for r in await self.store.list_memories(user_id=user_id, limit=SEARCH_READ_LIMIT) if float(r.confidence) >= MIN_CONFIDENCE]
        here = {"guild_id": guild_id, "channel_id": channel_id, "thread_id": thread_id}
        found = [(self._rank(r, score, here), r) for r, score in zip(records, await self._likeness(query, records), strict=True) if score >= self.min_relevance]
        found.sort(key=lambda pair: pair[0], reverse=True)
        return [record for _, record in found[: max(1, min(MAX_FOUND, int(limit)))]]

    @staticmethod
    async def _likeness(query: str, records: list[MemoryRecord]) -> list[float]:
        """How well each memory fits the query, from 0 to 1. Words found as typed are a full match. [REH]"""
        if not records:
            return []
        query, texts = without_label(query), [without_label(r.summary) for r in records]
        try:
            scores = await closeness(query, texts)
        except Exception as exc:  # noqa: BLE001 - whatever the model library raises, typed words still match
            logger.warning("memory.word_model_failed err=%s", f"{type(exc).__name__}: {exc}"[:200], extra={"subsys": "memory", "event": "memory.word_model_failed"})
            scores = [0.0] * len(texts)
        return [1.0 if has_words(text, query) else score for text, score in zip(texts, scores, strict=True)]

    @staticmethod
    def _rank(record: MemoryRecord, likeness: float, here: dict[str, str | None]) -> float:
        boost = next((bonus for place, bonus in NEARNESS if here[place] and str(here[place]) == str(getattr(record, place))), 0.0)
        return combined_score(
            likeness,
            record.importance,
            record.created_at,
            last_accessed_at=record.last_accessed_at,
            expires_at=record.expires_at,
            scope_boost=boost,
        )

    async def build_prompt_block(
        self,
        *,
        user_id: str | None,
        guild_id: str | None,
        channel_id: str | None,
        thread_id: str | None,
        query: str,
        max_chars: int | None = None,
        top_k: int | None = None,
        allow_sensitive: bool = False,
    ) -> str:
        if not self.enabled or not user_id:
            return ""

        requester = str(user_id)
        limit = int(max_chars or self.max_prompt_chars)
        # The user's whole profile, from every server: facts about a person
        # rarely resemble the message they are sending right now.
        profile = self._disclosable(await self._profile_items(requester), requester, allow_sensitive=allow_sensitive)
        if profile and not self.user_allows_memory(requester):
            return ""  # turned off means not used either, not only not saved [SFT]
        block = render_memory_block(profile, max_chars=sys.maxsize)
        if len(block) < limit:
            # Everything fits, so there is nothing to rank: the word model stays asleep. [PA]
            # Without memories this is "", never a canned sentence: the model repeats prompt text.
            return block

        found = await self.search_user_memories(
            requester,
            query,
            guild_id=guild_id,
            channel_id=channel_id,
            thread_id=thread_id,
            limit=top_k or self.top_k,
        )
        best = self._disclosable([self._prompt_item(r) for r in found], requester, allow_sensitive=allow_sensitive)
        ranked = {item["memory_id"] for item in best}
        return render_memory_block(best + [item for item in profile if item["memory_id"] not in ranked], max_chars=limit)

    @staticmethod
    def _disclosable(items: list[dict[str, Any]], requester: str, *, allow_sensitive: bool) -> list[dict[str, Any]]:
        """``requester``'s own memories (one without an owner is dropped), minus sensitive ones unless allowed. [SFT]"""
        if not items:
            return []
        own = [item for item in items if str((item.get("record") or {}).get("user_id") or "") == requester]
        safe = [item for item in own if allow_sensitive or is_public_safe(_memory_text(item))]
        logger.info(
            "memory.recall_scope user_id=%s candidates_before=%d candidates_after=%d",
            requester,
            len(items),
            len(safe),
            extra={
                "subsys": "memory",
                "event": "recall_scope",
                "user_id": requester,
                "detail": {"before": len(items), "after": len(safe), "sensitive_filtered": len(own) - len(safe)},
            },
        )
        return safe

    async def _profile_items(self, user_id: str) -> list[dict[str, Any]]:
        """Active memories owned by user_id in any server, best first, as prompt items."""
        records = [r for r in await self.store.list_memories(user_id=user_id, limit=PROFILE_READ_LIMIT) if float(r.confidence) >= MIN_CONFIDENCE]
        records.sort(key=lambda r: float(r.importance), reverse=True)  # stable: newest first within a tier
        return [self._prompt_item(r) for r in records]

    @staticmethod
    def _prompt_item(record: MemoryRecord) -> dict[str, Any]:
        return {"memory_id": record.memory_id, "document": record.summary, "record": record.to_dict()}

    async def _persist_batch(self, candidates: list[MemoryCandidate]) -> dict[str, int]:
        # Every writer ends here, so one check covers work that was queued before the opt-out.
        candidates = [c for c in candidates if self.user_allows_memory(c.user_id)]
        merged = 0
        for candidate in candidates:
            # Only dedupe inferred memories; explicit ones are user-intended.
            if candidate.source == "inferred_curated" and await self._merged_into_known(candidate):
                merged += 1
                continue
            await self.store.upsert_memory(candidate.to_record())
        return {"attempted": len(candidates), "inserted": len(candidates) - merged, "merged": merged}

    async def _merged_into_known(self, candidate: MemoryCandidate) -> bool:
        """Fold an inferred memory into the one that already says it. False when it is new."""
        text = candidate.summary or candidate.text
        if not text:
            return False
        known = await self.store.find_by_normalized_text(user_id=candidate.user_id, guild_id=candidate.guild_id, normalized_text=" ".join(text.lower().split()))
        if known is None and load_config().get("MEMORY_SEMANTIC_DEDUPE_ENABLED", True):
            known = await self._same_in_meaning(candidate, text)
        if known is None:
            return False
        await self._merge_into_existing(known, candidate)
        logger.info(
            "Inferred memory deduped",
            extra={
                "subsys": "memory",
                "event": "inferred_memory_deduped",
                "reason": "duplicate_merged",
                "user_id": candidate.user_id,
                "guild_id": candidate.guild_id,
                "existing_memory_id": known.memory_id,
            },
        )
        return True

    async def _same_in_meaning(self, candidate: MemoryCandidate, text: str) -> MemoryRecord | None:
        """The person's inferred memory that is closest to the text, if it is close enough to be the same fact."""
        records = [
            r
            for r in await self.store.list_memories(user_id=candidate.user_id, limit=SEARCH_READ_LIMIT)
            if r.source == "inferred_curated" and float(r.confidence) >= 0.4 and self._context_types_compatible(r.context_type, candidate.context_type)
        ]
        scores = await self._likeness(text, records)
        score, best = max(zip(scores, records, strict=True), key=lambda pair: pair[0], default=(0.0, None))
        return best if score >= SAME_FACT else None

    async def _merge_into_existing(self, existing: MemoryRecord, candidate: MemoryCandidate) -> None:
        """Keep the longer wording, and trust the memory a little more: it was said again."""
        existing.summary = max(existing.summary or "", candidate.summary or "", key=len)
        existing.importance = min(1.0, float(existing.importance) + 0.05)
        existing.confidence = min(1.0, float(existing.confidence) + 0.03)
        existing.updated_at = datetime.now(UTC).isoformat()
        await self.store.upsert_memory(existing)

    @staticmethod
    def _context_types_compatible(a: str, b: str) -> bool:
        # Allow merging within similar types.
        if a == b:
            return True
        close = {
            "user_preference",
            "recurring_instruction",
            "project_fact",
            "server_fact",
            "conversation_decision",
        }
        return a in close and b in close


async def get_memory_service(bot: Any | None = None) -> CuratedMemoryService:
    global _memory_service

    if _memory_service is not None:
        if bot is not None:
            _memory_service.bot = bot
        return _memory_service

    async with _memory_service_lock:
        if _memory_service is None:
            _memory_service = CuratedMemoryService(bot=bot)
            if _memory_service.enabled:
                await _memory_service.start()
    if bot is not None:
        _memory_service.bot = bot
    return _memory_service


async def start_memory_service(bot: Any | None = None) -> CuratedMemoryService:
    service = await get_memory_service(bot)
    await service.start()
    return service


async def stop_memory_service() -> None:
    global _memory_service
    if _memory_service is None:
        return
    await _memory_service.stop()


async def enqueue_inferred_memory(**kwargs: Any) -> bool:
    service = await get_memory_service()
    return await service.enqueue_inferred_memory(**kwargs)


async def add_explicit_memory(**kwargs: Any) -> MemoryRecord:
    service = await get_memory_service()
    return await service.add_explicit_memory(**kwargs)


async def build_memory_prompt_block(**kwargs: Any) -> str:
    service = await get_memory_service()
    return await service.build_prompt_block(**kwargs)


async def list_user_memories(user_id: str, limit: int = 20) -> list[MemoryRecord]:
    service = await get_memory_service()
    return await service.list_user_memories(user_id, limit=limit)


async def delete_memory(memory_id: str, *, owner_id: str | None = None) -> bool:
    service = await get_memory_service()
    return await service.delete_memory(memory_id, owner_id=owner_id)


async def wipe_user_memories(user_id: str) -> int:
    service = await get_memory_service()
    return await service.wipe_user_memories(user_id)


async def search_user_memories(
    user_id: str,
    query: str,
    *,
    guild_id: str | None = None,
    channel_id: str | None = None,
    thread_id: str | None = None,
    limit: int = 8,
) -> list[MemoryRecord]:
    service = await get_memory_service()
    return await service.search_user_memories(
        user_id,
        query,
        guild_id=guild_id,
        channel_id=channel_id,
        thread_id=thread_id,
        limit=limit,
    )
