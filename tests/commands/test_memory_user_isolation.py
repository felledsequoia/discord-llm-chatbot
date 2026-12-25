"""One user's saved memories never reach another user, and only their owner can remove them. [SFT]

The real service on a real SQLite store. Only the vector index is faked: it ignores the owner
filter and hands back everyone's memories, so the code around it has to keep them apart.
"""

from __future__ import annotations

import pytest

from bot.memory import service as service_module
from bot.memory.curator import CuratedMemoryCurator
from bot.memory.persistent_store import PersistentMemoryStore
from bot.memory.service import MEMORY_BLOCK_HEADER, CuratedMemoryService

ALICE, BOB = "111", "222"
PLACE = {"guild_id": "555", "channel_id": "777", "thread_id": None}


class LeakyIndex:
    def __init__(self) -> None:
        self.rows: dict[str, tuple[str, dict]] = {}

    async def initialize(self) -> None:
        return None

    async def upsert(self, memory_id, document, metadata):
        self.rows[memory_id] = (document, metadata)
        return memory_id

    async def delete(self, memory_id):
        self.rows.pop(memory_id, None)

    async def delete_many(self, ids):
        for memory_id in ids:
            self.rows.pop(memory_id, None)

    async def query(self, query, top_k=6, where=None):
        return [{"memory_id": m, "document": doc, "metadata": meta, "semantic_score": 0.9} for m, (doc, meta) in self.rows.items()]


@pytest.fixture
async def svc(tmp_path, monkeypatch):
    service = CuratedMemoryService(bot=None)
    service.enabled = True
    service.store = PersistentMemoryStore(tmp_path / "m.db")
    await service.store.initialize()
    service.semantic_store = LeakyIndex()
    service.curator = CuratedMemoryCurator()
    monkeypatch.setattr(service_module, "_memory_service", service)
    return service


async def _remember(svc, user_id: str, text: str):
    return await svc.add_explicit_memory(user_id=user_id, text=text, **PLACE)


async def test_listing_and_searching_show_only_your_own(svc):
    await _remember(svc, ALICE, "i play the cello")
    mine = await _remember(svc, BOB, "i play the drums")
    assert [r.memory_id for r in await svc.list_user_memories(BOB)] == [mine.memory_id]
    assert [r.memory_id for r in await svc.search_user_memories(BOB, "what do i play", guild_id="555")] == [mine.memory_id]


@pytest.mark.parametrize("room", [1200, len(MEMORY_BLOCK_HEADER) + 45])  # all of it fits; only one does, so search ranks them
async def test_prompt_never_carries_someone_elses_memory(svc, monkeypatch, room):
    theirs = await _remember(svc, ALICE, "i play the cello")
    for text in ("i play the drums", "i collect old stamps"):
        await _remember(svc, BOB, text)

    async def search(query, **kwargs):  # even if the search itself were to return it
        return [{"memory_id": theirs.memory_id, "document": theirs.summary, "record": theirs.to_dict()}]

    monkeypatch.setattr(svc, "semantic_search", search)
    block = await svc.build_prompt_block(user_id=BOB, query="music", max_chars=room, **PLACE)
    assert MEMORY_BLOCK_HEADER in block
    assert "cello" not in block


async def test_memory_that_is_switched_off_is_not_used_either(svc, monkeypatch):
    for user in (ALICE, BOB):
        await _remember(svc, user, "i play the cello")
    monkeypatch.setattr(svc, "user_allows_memory", lambda user_id: user_id != ALICE)
    assert await svc.build_prompt_block(user_id=ALICE, query="music", **PLACE) == ""
    assert "cello" in await svc.build_prompt_block(user_id=BOB, query="music", **PLACE)


async def test_only_the_owner_can_delete(svc):
    theirs = await _remember(svc, ALICE, "i play the cello")
    assert await service_module.delete_memory(theirs.memory_id, owner_id=BOB) is False
    assert len(await svc.list_user_memories(ALICE)) == 1
    assert await service_module.delete_memory(theirs.memory_id, owner_id=ALICE) is True
    assert await svc.list_user_memories(ALICE) == []


async def test_wiping_leaves_other_people_alone(svc):
    await _remember(svc, ALICE, "i play the cello")
    await _remember(svc, BOB, "i play the drums")
    assert await svc.wipe_user_memories(BOB) == 1
    assert await svc.list_user_memories(BOB) == []
    assert len(await svc.list_user_memories(ALICE)) == 1
    assert len(svc.semantic_store.rows) == 1
