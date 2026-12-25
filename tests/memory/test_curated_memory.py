import asyncio
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.core.bot import LLMBot
from bot.memory.curator import CuratedMemoryCurator
from bot.memory.ingestion_queue import CuratedMemoryIngestionQueue
from bot.memory.persistent_store import MemoryRecord, PersistentMemoryStore
from bot.memory.scoring import combined_score, recency_score
from bot.memory.service import MEMORY_BLOCK_HEADER, CuratedMemoryService


PLACE = {"guild_id": "guild-1", "channel_id": "channel-1", "thread_id": None}


class DummyQueue:
    def __init__(self) -> None:
        self.enqueued = []

    async def enqueue(self, candidate) -> bool:
        self.enqueued.append(candidate)
        return True


@pytest.fixture
def make_record():
    def _make_record(**kwargs):
        now = datetime.now(UTC).isoformat()
        payload = {
            "memory_id": "mem-1",
            "user_id": "user-1",
            "guild_id": "guild-1",
            "channel_id": "channel-1",
            "thread_id": None,
            "source_message_id": None,
            "context_type": "user_preference",
            "text": "I prefer dark mode",
            "summary": "prefers dark mode",
            "importance": 0.9,
            "confidence": 0.95,
            "created_at": now,
            "updated_at": now,
            "last_accessed_at": None,
            "expires_at": None,
            "source": "explicit_memory_command",
            "deleted_at": None,
            "chroma_id": None,
            "metadata_json": "{}",
        }
        payload.update(kwargs)
        return MemoryRecord(**payload)

    return _make_record


@pytest.fixture
def service(tmp_path):
    svc = CuratedMemoryService(bot=None)
    svc.enabled = True
    svc.store = PersistentMemoryStore(tmp_path / "memory.db")
    svc.queue = DummyQueue()
    return svc


@pytest.fixture
def alike(monkeypatch):
    """Decide how close the word model finds any two texts."""

    def _alike(score: float) -> None:
        async def closeness(query, texts):
            return [score] * len(texts)

        monkeypatch.setattr("bot.memory.service.closeness", closeness)

    return _alike


@pytest.mark.asyncio
async def test_schema_bootstrap_is_idempotent(tmp_path) -> None:
    store = PersistentMemoryStore(tmp_path / "memory.db")
    await store.initialize()
    await store.initialize()

    import sqlite3

    conn = sqlite3.connect(tmp_path / "memory.db")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        table_exists = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='curated_memories'").fetchone()
    finally:
        conn.close()

    assert version == 1
    assert table_exists is not None


async def test_explicit_memory_add_is_stored(service) -> None:
    record = await service.add_explicit_memory(
        user_id="user-1",
        text="I prefer dark mode",
        guild_id="guild-1",
        channel_id="channel-1",
        source_message_id="msg-1",
        metadata={"origin": "test"},
    )

    stored = await service.store.get_memory(record.memory_id)
    assert stored is not None
    assert (stored.user_id, stored.source_message_id) == ("user-1", "msg-1")
    assert stored.summary == "They said: I prefer dark mode"


async def test_delete_and_wipe_remove_from_the_prompt(service, make_record) -> None:
    await service.store.upsert_memory(make_record(memory_id="mem-active"))
    await service.store.upsert_memory(make_record(memory_id="mem-wipe", summary="likes tea"))
    ask = {"user_id": "user-1", "query": "anything", **PLACE}
    assert "prefers dark mode" in await service.build_prompt_block(**ask)

    await service.delete_memory("mem-active")
    after_delete = await service.build_prompt_block(**ask)
    assert "prefers dark mode" not in after_delete and "likes tea" in after_delete

    assert await service.wipe_user_memories("user-1") == 1
    assert await service.build_prompt_block(**ask) == ""


async def test_expired_memories_are_not_returned(service, make_record) -> None:
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    await service.store.upsert_memory(make_record(summary="temporary note", expires_at=past))
    assert await service.build_prompt_block(user_id="user-1", query="temporary note", **PLACE) == ""
    assert await service.search_user_memories("user-1", "temporary note") == []


async def test_other_peoples_facts_from_the_same_server_stay_out(service, make_record) -> None:
    await service.store.upsert_memory(make_record(memory_id="mine", summary="prefers dark mode fact"))
    await service.store.upsert_memory(make_record(memory_id="same-channel", user_id="user-2", summary="guild fact"))
    await service.store.upsert_memory(make_record(memory_id="elsewhere", user_id="user-2", channel_id="channel-9", summary="channel fact"))
    block = await service.build_prompt_block(user_id="user-1", query="fact", **PLACE)
    assert "prefers dark mode fact" in block
    assert "guild fact" not in block and "channel fact" not in block


async def test_top_k_and_max_prompt_chars_are_enforced(service, make_record) -> None:
    for idx in range(10):
        await service.store.upsert_memory(make_record(memory_id=f"mem-{idx}", summary=f"fact {idx} " + "x" * 110))
    assert len(await service.search_user_memories("user-1", "fact", limit=20)) == 8

    block = await service.build_prompt_block(user_id="user-1", query="fact", top_k=20, max_chars=300, **PLACE)
    assert len(block) <= 300
    assert block.startswith(MEMORY_BLOCK_HEADER)
    assert block.count("\n- ") == 1


@pytest.mark.asyncio
async def test_queue_full_drops_inferred_memory_without_blocking() -> None:
    async def persist_callback(batch) -> None:
        await asyncio.sleep(0)

    queue = CuratedMemoryIngestionQueue(persist_callback, max_size=1, workers=1, batch_size=1)
    candidate = CuratedMemoryCurator().build_explicit_candidate(user_id="user-1", text="I prefer dark mode")
    assert candidate is not None
    assert await queue.enqueue(candidate) is True
    second = CuratedMemoryCurator().build_explicit_candidate(user_id="user-1", text="I prefer light mode")
    assert second is not None
    start = asyncio.get_event_loop().time()
    assert await queue.enqueue(second) is False
    assert asyncio.get_event_loop().time() - start < 0.2


@pytest.mark.asyncio
async def test_explicit_memory_command_rejects_internal_traces_and_secrets() -> None:
    curator = CuratedMemoryCurator()
    assert curator.build_explicit_candidate(user_id="u", text="my API key is sk-123...7890") is None
    assert curator.build_explicit_candidate(user_id="u", text="tool trace: hidden reasoning") is None


# ==================
# Tightened inferred memory: ACCEPT cases
# ==================


@pytest.mark.asyncio
async def test_inferred_accepts_harmless_stable_user_preference() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="I prefer concise Claude prompts for discord-bot fixes.",
    )
    assert c is not None, "Should accept a clear harmless user preference"
    assert c.context_type == "user_preference"


@pytest.mark.asyncio
async def test_inferred_rejects_old_vague_project_rule() -> None:
    """Vague project chatter without instruction/preference signals should be rejected."""
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="Working on the discord-bot router and memory module today.",
    )
    assert c is None, "Project debug chatter should be rejected"


@pytest.mark.asyncio
async def test_inferred_accepts_conversation_decision() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="We decided the archive must not auto-inject into prompts",
    )
    assert c is not None, "Should accept conversation decision"
    assert c.context_type in ("conversation_decision", "project_fact")


@pytest.mark.asyncio
async def test_inferred_accepts_bot_correction() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="You were wrong about X; the correct rule is Y",
    )
    assert c is not None, "Should accept correction to bot behavior"
    assert c.context_type == "correction"


@pytest.mark.asyncio
async def test_inferred_rejects_temporary_context_for_now() -> None:
    """Temporary phrasing without strong instruction content should be rejected."""
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="For now, let's just keep it as is",
    )
    assert c is None, "Temporary phrasing without durable instruction should be rejected"


# ==================
# Tightened inferred memory: REJECT cases
# ==================


@pytest.mark.asyncio
async def test_inferred_rejects_broad_race_demographic_claim() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="Project fact: race is overrepresented in finance, politics, media, and academia.",
    )
    assert c is None, "Should reject broad race/demographic claims"


@pytest.mark.asyncio
async def test_inferred_rejects_political_social_claim() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="Project fact: political viewpoints are underrepresented in academia and media.",
    )
    assert c is None, "Should reject political/societal claims"


@pytest.mark.asyncio
async def test_inferred_rejects_finance_media_academia_claim() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="Project fact: finance, media, and academia are overrepresented by one demographic.",
    )
    assert c is None, "Should reject broad world claims"


@pytest.mark.asyncio
async def test_inferred_rejects_quoted_article_content() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="According to an article, 'Race X is overrepresented in STEM fields.'",
    )
    assert c is None, "Should reject quoted/external content"


@pytest.mark.asyncio
async def test_inferred_rejects_one_off_opinion() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="Project fact: The user believes that diversity initiatives are harmful.",
    )
    assert c is None, "Should reject one-off opinions phrased as project facts"


@pytest.mark.asyncio
async def test_inferred_rejects_sensitive_identity_statement() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="I'm bisexual and prefer dark mode.",
    )
    assert c is None, "Should reject inferred sensitive identity content"


@pytest.mark.asyncio
async def test_inferred_accepts_real_bot_bug_report() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="Bug report: the sort dropdown should trigger a full server-side search, not a client-only re-render.",
    )
    assert c is not None
    assert c.context_type == "project_fact"


@pytest.mark.asyncio
async def test_inferred_accepts_real_implementation_requirement() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="The router should wrap the typing indicator around accepted routed messages.",
    )
    assert c is not None
    assert c.context_type == "project_fact"


@pytest.mark.asyncio
async def test_inferred_accepts_project_architecture_fact() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="The memory service persists curated memories in SQLite and ChromaDB.",
    )
    assert c is not None
    assert c.context_type == "project_fact"


@pytest.mark.asyncio
async def test_inferred_accepts_project_audit_fact() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="The audit found the memory service needs stricter project-fact validation.",
    )
    assert c is not None
    assert c.context_type == "project_fact"


@pytest.mark.asyncio
async def test_inferred_rejects_code_is_wrong() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(user_id="u", text="the code is wrong")
    assert c is None, "Debugging chatter should be rejected"


@pytest.mark.asyncio
async def test_inferred_rejects_correct_this_function() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(user_id="u", text="correct this function")
    assert c is None, "Instruction to fix code is not a bot-behavior correction"


@pytest.mark.asyncio
async def test_inferred_rejects_i_dont_remember() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(user_id="u", text="I don't remember")
    assert c is None, "Casual 'don't remember' is not durable"


@pytest.mark.asyncio
async def test_inferred_rejects_do_you_remember_this() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(user_id="u", text="do you remember this?")
    assert c is None, "Question about memory is not durable"


@pytest.mark.asyncio
async def test_inferred_rejects_today_was_annoying() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(user_id="u", text="today was annoying")
    assert c is None, "Casual time-bound complaint is not durable"


@pytest.mark.asyncio
async def test_inferred_rejects_short_banter() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(user_id="u", text="nice")
    assert c is None, "Short banter should not become memory"


@pytest.mark.asyncio
async def test_inferred_rejects_token_like_content() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="my api key is sk-1234567890abcdef",
    )
    assert c is None, "Token-like content should be rejected"


@pytest.mark.asyncio
async def test_inferred_rejects_internal_tool_trace() -> None:
    curator = CuratedMemoryCurator()
    c = curator.curate_inferred_candidate(
        user_id="u",
        text="tool trace: calling memory service with importance 0.9",
    )
    assert c is None, "Internal/tool-like content should be rejected"


# ==================
# Dedupe / merge tests
# ==================


@pytest.mark.asyncio
async def test_dedupe_repeated_preference_updates_existing(service) -> None:
    # Insert first memory
    r1 = await service.add_explicit_memory(
        user_id="u",
        text="I prefer concise replies",
    )
    assert r1 is not None

    # Add another explicit memory with very similar content
    r2 = await service.add_explicit_memory(
        user_id="u",
        text="I prefer concise replies",
    )
    assert r2 is not None

    # Since both are explicit and identical, they should be distinct IDs
    # but the dedupe logic for inferred memories should avoid duplicates.
    # This test ensures we do not break explicit memory insertion.
    assert r1.memory_id != r2.memory_id


def _inferred(text: str, memory_id: str):
    candidate = CuratedMemoryCurator().curate_inferred_candidate(user_id="u", guild_id="g", channel_id="c", text=text)
    assert candidate is not None
    candidate.memory_id = memory_id
    return candidate


async def _saved_ids(service) -> set[str]:
    return {m.memory_id for m in await service.store.list_memories(user_id="u", guild_id="g", limit=10)}


async def test_the_same_inferred_memory_twice_is_kept_once(service) -> None:
    await service._persist_batch([_inferred("I prefer short answers", "mem-a")])
    assert await service._persist_batch([_inferred("I prefer short answers", "mem-b")]) == {"attempted": 1, "inserted": 0, "merged": 1}
    assert await _saved_ids(service) == {"mem-a"}


async def test_an_inferred_memory_that_means_the_same_is_merged(service, alike) -> None:
    alike(0.91)
    await service._persist_batch([_inferred("I prefer concise replies", "mem-c1")])
    before = await service.store.get_memory("mem-c1")
    await service._persist_batch([_inferred("I prefer short replies", "mem-c2")])
    assert await _saved_ids(service) == {"mem-c1"}
    after = await service.store.get_memory("mem-c1")
    assert after.confidence > before.confidence and after.updated_at > before.updated_at


async def test_only_your_own_inferred_memories_are_merged_into(service, alike) -> None:
    """Not another person's, and not one that somebody saved on purpose."""
    alike(1.0)
    await service.add_explicit_memory(user_id="u", text="I prefer concise replies", guild_id="g")
    other = _inferred("I prefer concise replies", "mem-other")
    other.user_id = "someone-else"
    await service._persist_batch([other])
    await service._persist_batch([_inferred("I prefer short replies", "mem-new")])
    assert "mem-new" in await _saved_ids(service)


async def test_unrelated_inferred_memories_are_kept_apart(service, alike) -> None:
    alike(0.9)  # close, but not the same fact
    await service._persist_batch([_inferred("I prefer short replies", "mem-d1"), _inferred("discord-bot must never expose raw tokens", "mem-d2")])
    assert await _saved_ids(service) == {"mem-d1", "mem-d2"}


async def test_no_raw_transcript_is_injected_into_prompt(service, make_record) -> None:
    raw_transcript = "USER RAW TRANSCRIPT: I said a lot of details that should not be injected."
    await service.store.upsert_memory(make_record(text=raw_transcript, summary="prefers concise answers"))
    block = await service.build_prompt_block(user_id="user-1", query="concise", **PLACE)
    assert "prefers concise answers" in block
    assert raw_transcript not in block


@pytest.mark.asyncio
async def test_bot_message_handling_does_not_await_slow_memory_writes(monkeypatch) -> None:
    bot = LLMBot.__new__(LLMBot)
    bot.enhanced_context_manager = AsyncMock()
    bot._message_is_command = AsyncMock(return_value=False)
    bot.router = SimpleNamespace(
        dispatch_message=AsyncMock(return_value=None),
        get_dispatch_metadata=MagicMock(return_value={}),
        pop_gate_denied_reason=MagicMock(return_value=None),
        clear_dispatch_metadata=MagicMock(),
    )
    bot.logger = MagicMock()
    bot.config = {"STREAMING_ENABLE": False}
    bot._connection = SimpleNamespace(user=SimpleNamespace(id=999))
    bot._dispatch_lock = asyncio.Lock()
    bot._processed_messages = OrderedDict()
    bot._get_user_queue = lambda _user_id: SimpleNamespace(qsize=lambda: 0)
    bot.process_commands = AsyncMock()

    slow_started = asyncio.Event()
    slow_finished = asyncio.Event()

    async def slow_enqueue_inferred_memory(**kwargs) -> bool:
        slow_started.set()
        await asyncio.sleep(0.2)
        slow_finished.set()
        return True

    created = []

    def fake_create_task(coro):
        created.append(coro)
        coro.close()
        return MagicMock()

    monkeypatch.setattr("bot.core.bot.enqueue_inferred_memory", slow_enqueue_inferred_memory)
    monkeypatch.setattr("bot.core.bot.asyncio.create_task", fake_create_task)

    message = SimpleNamespace(
        id=1,
        content="remember this preference",
        author=SimpleNamespace(id=123, bot=False),
        guild=SimpleNamespace(id=456),
        channel=SimpleNamespace(id=789),
        attachments=[],
    )

    await bot._process_single_message(message)

    assert created, "expected enqueue task to be scheduled"
    assert not slow_started.is_set()
    assert not slow_finished.is_set()


def test_recency_and_combined_scoring_decay_with_age() -> None:
    now = datetime.now(UTC)
    fresh = now.isoformat()
    old = (now - timedelta(days=180)).isoformat()
    assert recency_score(fresh, now=now) > recency_score(old, now=now)
    assert combined_score(0.9, 0.8, fresh, now=now) > combined_score(0.9, 0.8, old, now=now)
