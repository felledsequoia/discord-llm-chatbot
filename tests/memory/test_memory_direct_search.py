"""Saved memories live in one SQLite file: nothing else to open, deleted means gone, and ids work.

A person has a few dozen short memories. They used to be copied into a vector database that took
2 to 5 seconds to open after every restart, and that kept deleted text.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from bot.commands.memory_cmds import MemoryCommands
from bot.memory import profile_extractor as pe
from bot.memory import scoring
from bot.memory import service as service_module
from bot.memory.curator import CuratedMemoryCurator, without_label
from bot.memory.persistent_store import PersistentMemoryStore
from bot.memory.service import MEMORY_BLOCK_HEADER, CuratedMemoryService

ME, THEM = "111", "222"
PLACE = {"guild_id": "555", "channel_id": "777", "thread_id": None}


@pytest.fixture
async def svc(tmp_path, monkeypatch):
    service = CuratedMemoryService()
    service.enabled = True
    service.store = PersistentMemoryStore(tmp_path / "memory.db")
    service.curator = CuratedMemoryCurator()
    monkeypatch.setattr(service_module, "_memory_service", service)
    yield service
    if service.extractor is not None:
        await service.extractor.stop()


@pytest.fixture
def everything_is_alike(monkeypatch):
    """A word model that finds every memory a close match to anything."""

    async def closeness(query, texts):
        return [0.9] * len(texts)

    monkeypatch.setattr("bot.memory.service.closeness", closeness, raising=False)


async def _save(svc, *texts: str, user_id: str = ME) -> list:
    return [await svc.add_explicit_memory(user_id=user_id, text=text, **PLACE) for text in texts]


async def _left(svc, user_id: str = ME) -> set[str]:
    return {r.memory_id for r in await svc.list_user_memories(user_id, limit=100)}


def _on_disk(folder) -> bytes:
    return b"".join(path.read_bytes() for path in folder.rglob("*") if path.is_file())


@pytest.fixture
def compared(monkeypatch) -> list[str]:
    """Everything that the word model was given to read. It finds nothing alike."""
    read = []

    async def closeness(query, texts):
        read.extend([query, *texts])
        return [0.0] * len(texts)

    monkeypatch.setattr("bot.memory.service.closeness", closeness)
    return read


# --- the label in front of a memory ("They said: ") is not part of it -----------------------------


async def test_a_search_compares_the_memory_without_its_label(svc, compared):
    await _save(svc, "i play the cello")
    assert await svc.search_user_memories(ME, "said") == []
    assert compared == ["said", "i play the cello"]


async def test_opposite_facts_are_not_the_same_because_of_an_equal_label(svc, compared):
    """With "They said: " in front of both, the model rated these two 0.91, and only the longer one was kept."""
    for text in ("I prefer mushrooms", "I prefer no mushrooms"):
        await svc._persist_batch([svc.curator.curate_inferred_candidate(user_id=ME, text=text, **PLACE)])
    assert compared == ["I prefer no mushrooms", "I prefer mushrooms"]
    assert len(await _left(svc)) == 2


@pytest.mark.parametrize(
    ("summary", "memory"),
    [("They said: i like tea: green tea", "i like tea: green tea"), ("Decision: no pings", "no pings"), ("Favourite film: Alien", "Favourite film: Alien"), ("likes tea", "likes tea"), ("", "")],
)
def test_only_our_own_labels_are_taken_off(summary, memory):
    assert without_label(summary) == memory


async def test_a_percent_sign_is_only_a_percent_sign(svc):
    """It was a wildcard, so "100% dark mode" counted as said before, and a new fact was dropped."""
    await _save(svc, "i give 100 reasons for dark mode")
    assert await svc.store.find_by_normalized_text(user_id=ME, guild_id=None, normalized_text="100% dark mode") is None
    assert await svc.store.find_by_normalized_text(user_id=ME, guild_id=None, normalized_text="100 reasons for dark") is not None


# --- nothing else to open -------------------------------------------------------------------------


async def test_saving_searching_and_deleting_never_open_a_vector_database(svc, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("opened a vector database for a few short memories")

    monkeypatch.setattr("bot.rag.chroma_backend.ChromaRAGBackend.__init__", refuse)
    (memory,) = await _save(svc, "i play the cello")
    assert "cello" in await svc.build_prompt_block(user_id=ME, query="music", **PLACE)
    assert await svc.search_user_memories(ME, "cello")
    assert await svc.delete_memory(memory.memory_id, owner_id=ME)
    assert await svc.wipe_user_memories(ME) == 0


async def test_saving_does_not_need_the_word_model(svc, monkeypatch):
    async def broken(query, texts):
        raise AssertionError("asked the model")

    monkeypatch.setattr("bot.memory.service.closeness", broken, raising=False)
    await _save(svc, "i play the cello", "i collect old stamps")
    assert len(await _left(svc)) == 2


async def test_without_the_word_model_a_block_that_is_too_long_still_goes_out(svc, monkeypatch):
    async def broken(query, texts):
        raise OSError("model file is missing")

    monkeypatch.setattr("bot.memory.service.closeness", broken, raising=False)
    await _save(svc, "i play the cello", "i collect old stamps")
    room_for_one = len(MEMORY_BLOCK_HEADER) + 45
    block = await svc.build_prompt_block(user_id=ME, query="hello there", max_chars=room_for_one, **PLACE)
    assert block.count("\n- ") == 1


# --- search ---------------------------------------------------------------------------------------


async def test_search_finds_the_words_as_typed_even_when_the_model_sees_no_likeness(svc, monkeypatch):
    async def nothing_alike(query, texts):
        return [0.0] * len(texts)

    monkeypatch.setattr("bot.memory.service.closeness", nothing_alike, raising=False)
    await _save(svc, "i am building a 65 percent keyboard", "i work in education")
    assert [r.summary for r in await svc.search_user_memories(ME, "65")] == ["They said: i am building a 65 percent keyboard"]
    assert await svc.search_user_memories(ME, "cat") == []  # not the middle of "education"


async def test_search_gives_the_best_match_first_and_drops_the_unrelated(svc, monkeypatch):
    scores = {"cello": 0.4, "stamps": 0.8, "radios": 0.1}

    async def closeness(query, texts):
        return [next(score for word, score in scores.items() if word in text) for text in texts]

    monkeypatch.setattr("bot.memory.service.closeness", closeness, raising=False)
    await _save(svc, "i play the cello", "i collect old stamps", "i restore radios")
    assert [r.summary.split()[-1] for r in await svc.search_user_memories(ME, "hobbies")] == ["stamps", "cello"]


@pytest.mark.usefixtures("everything_is_alike")
async def test_search_returns_no_more_than_asked_and_only_your_own(svc):
    await _save(svc, *(f"i like band number {n}" for n in range(12)))
    await _save(svc, "i play the cello", user_id=THEM)
    assert len(await svc.search_user_memories(ME, "music", limit=2)) == 2
    assert len(await svc.search_user_memories(ME, "music", limit=20)) == 8
    assert [r.user_id for r in await svc.search_user_memories(THEM, "music")] == [THEM]
    assert await svc.search_user_memories(ME, "   ") == []


async def test_a_memory_from_this_channel_wins_between_equals(svc, monkeypatch):
    async def closeness(query, texts):
        return [0.5] * len(texts)

    monkeypatch.setattr("bot.memory.service.closeness", closeness, raising=False)
    here = await svc.add_explicit_memory(user_id=ME, text="i play the cello", **PLACE)
    await svc.add_explicit_memory(user_id=ME, text="i collect stamps", guild_id="555", channel_id="other")
    await svc.add_explicit_memory(user_id=ME, text="i restore radios", guild_id="elsewhere")
    found = await svc.search_user_memories(ME, "hobbies", **PLACE)
    assert found[0].memory_id == here.memory_id


async def test_closeness_is_the_cosine_and_each_text_is_read_once(monkeypatch):
    read: list[str] = []
    vectors = {"q": [1.0, 0.0], "same": [1.0, 0.0], "half": [0.5, 0.75**0.5], "other": [0.0, 1.0], "against": [-1.0, 0.0]}

    class Model:
        async def encode_single(self, text):
            read.append(text)
            return np.array(vectors[text])

    monkeypatch.setattr(scoring, "_embedder", Model, raising=False)
    assert await scoring.closeness("q", ["same", "half", "other", "against"]) == pytest.approx([1.0, 0.5, 0.0, 0.0])
    assert sorted(read) == sorted(vectors)


async def test_the_bot_goes_on_while_the_word_model_loads(monkeypatch):
    threads = []

    def load():
        threads.append(threading.current_thread())
        return SimpleNamespace(encode_single=AsyncMock(return_value=np.array([1.0])))

    monkeypatch.setattr(scoring, "_embedder", load)
    assert await scoring.closeness("pets", ["has a cat"]) == [1.0]
    assert threads and threading.main_thread() not in threads


async def test_a_page_pasted_as_the_question_is_cut_before_the_model_reads_it(monkeypatch):
    longest: list[int] = []

    class Model:
        async def encode_single(self, text):
            longest.append(len(text))
            return np.array([1.0])

    monkeypatch.setattr(scoring, "_embedder", Model, raising=False)
    await scoring.closeness("word " * 12_000, ["short"])
    assert max(longest) <= 2_000


# --- deleted means gone ---------------------------------------------------------------------------


async def test_a_deleted_memory_leaves_no_text_on_the_disk(svc, tmp_path):
    secret, kept = await _save(svc, "my zebra is called Quagmire", "i play the cello")
    assert b"Quagmire" in _on_disk(tmp_path)
    assert await svc.delete_memory(secret.memory_id, owner_id=ME)
    assert await _left(svc) == {kept.memory_id}
    assert b"Quagmire" not in _on_disk(tmp_path)
    assert b"cello" in _on_disk(tmp_path)


async def test_a_wipe_leaves_no_text_on_the_disk_not_even_of_hidden_rows(svc, tmp_path):
    hidden, _seen = await _save(svc, "my zebra is called Quagmire", "my boat is called Quagmire")
    await _save(svc, "i play the cello", user_id=THEM)
    assert await svc.store.quarantine_memory(hidden.memory_id)
    assert await svc.wipe_user_memories(ME) == 1  # the number they could see
    assert b"Quagmire" not in _on_disk(tmp_path)
    assert len(await _left(svc, THEM)) == 1


async def test_a_quarantined_memory_is_hidden_but_an_operator_can_bring_it_back(svc, tmp_path):
    (memory,) = await _save(svc, "i play the cello")
    assert await svc.store.quarantine_memory(memory.memory_id)
    assert await _left(svc) == set()
    assert await svc.search_user_memories(ME, "cello") == []
    assert await svc.build_prompt_block(user_id=ME, query="music", **PLACE) == ""
    with sqlite3.connect(tmp_path / "memory.db") as conn:
        conn.execute("UPDATE curated_memories SET deleted_at = NULL")
    assert await _left(svc) == {memory.memory_id}


# --- what waits to be learned ---------------------------------------------------------------------


async def test_a_wipe_also_drops_the_messages_that_wait_to_be_learned(svc):
    svc.extractor = pe.ProfileExtractor(svc, every_n=99)
    for user in (ME, THEM):
        svc.extractor.add_message(user_id=user, text="i just moved to leeds", guild_id=None, message_id=None)
    await svc.wipe_user_memories(ME)
    assert await svc.extractor.flush(ME) is None
    assert svc.extractor._buffers.keys() == {THEM}


@pytest.fixture
async def learning(svc):
    """A learning pass that waits for the model. ``set()`` lets the model answer."""
    asked, answer = asyncio.Event(), asyncio.Event()

    async def slow_model(**_kwargs):
        asked.set()
        await answer.wait()
        return {"text": json.dumps({"add": [{"text": "Lives in Leeds"}]})}

    svc.extractor = pe.ProfileExtractor(svc, every_n=1, generate=slow_model)
    svc.extractor.add_message(user_id=ME, text="i just moved to leeds", guild_id=None, message_id=None)
    await asyncio.wait_for(asked.wait(), 5)
    return answer


async def test_stopping_leaves_no_learning_pass_behind(svc, learning):
    svc.extractor.add_message(user_id=ME, text="a newer message", guild_id=None, message_id=None)
    await svc.extractor.stop()
    learning.set()
    assert not [task for task in asyncio.all_tasks() if task.get_name().startswith("memory-profile")]
    assert await _left(svc) == set()


@pytest.mark.parametrize("newer_message", [False, True])
async def test_a_wipe_stops_a_learning_pass_that_is_under_way(svc, learning, newer_message):
    if newer_message:  # it sets a timer of its own, in the place of the one that runs the pass
        svc.extractor.add_message(user_id=ME, text="a newer message", guild_id=None, message_id=None)
    await svc.wipe_user_memories(ME)
    learning.set()
    for _ in range(20):
        await asyncio.sleep(0.01)
    assert await _left(svc) == set()
    svc.extractor.add_message(user_id=ME, text="i play the cello", guild_id=None, message_id=None)  # and it still learns
    for _ in range(100):
        await asyncio.sleep(0.01)
        if await _left(svc):
            break
    assert len(await _left(svc)) == 1


async def test_a_corrected_fact_is_saved_before_the_old_one_goes(svc, monkeypatch):
    async def model(**_kwargs):
        return {"text": json.dumps({"update": [{"id": "f1", "text": "Lives in York"}]})}

    svc.extractor = pe.ProfileExtractor(svc, every_n=99, generate=model)
    old = await svc.add_explicit_memory(user_id=ME, text="Lives in Leeds", source=pe.PROFILE_SOURCE)
    svc.extractor.add_message(user_id=ME, text="i moved to york", guild_id=None, message_id=None)

    with monkeypatch.context() as patch:
        patch.setattr(svc.store, "upsert_memory", AsyncMock(side_effect=sqlite3.OperationalError("disk is full")))
        await svc.extractor.flush(ME)
    assert await _left(svc) == {old.memory_id}

    await svc.extractor.flush(ME)  # the messages were kept for another try
    assert [r.summary for r in await svc.list_user_memories(ME)] == ["Lives in York"]


# --- !memory-del ----------------------------------------------------------------------------------


@pytest.fixture
def ask(svc):
    """Type ``!memory-del <words>`` as ME; returns what the bot says."""
    cog = MemoryCommands(SimpleNamespace(router=None))

    async def _ask(words: str) -> str:
        ctx = SimpleNamespace(author=SimpleNamespace(id=int(ME)), send=AsyncMock())
        await cog._delete_curated_memory(ctx, words)
        return "\n".join(str(call.args[0] if call.args else call.kwargs.get("content")) for call in ctx.send.await_args_list)

    return _ask


@pytest.mark.usefixtures("everything_is_alike")
async def test_memory_del_takes_the_short_id_that_the_bot_shows(svc, ask):
    cello, stamps = await _save(svc, "i play the cello", "i collect old stamps")
    said = await ask(cello.memory_id[:8].upper())
    assert "✅" in said and "cello" in said
    assert await _left(svc) == {stamps.memory_id}
    assert "✅" in await ask(stamps.memory_id)
    assert await _left(svc) == set()


@pytest.mark.usefixtures("everything_is_alike")
async def test_memory_del_never_guesses(svc, ask):
    before = {r.memory_id for r in await _save(svc, "i play the cello", "i work in education")}
    await _save(svc, "i own a cat", user_id=THEM)
    for words in ("00000000-dead", "music", "cat", "%", "_"):
        said = await ask(words)
        assert "❌" in said and "✅" not in said, words
    assert await _left(svc) == before
    assert len(await _left(svc, THEM)) == 1


async def test_memory_del_does_not_take_the_start_of_an_id_for_the_id(svc, ask):
    (cello,) = await _save(svc, "i play the cello")
    assert "❌" in await ask(cello.memory_id[:4])
    assert await _left(svc) == {cello.memory_id}


async def test_memory_del_by_words_deletes_a_single_match_and_asks_when_there_are_more(svc, ask):
    red, blue, stamps = await _save(svc, "my red bike is fast", "my blue bike is slow", "i collect old stamps")
    said = await ask("bike")
    assert "✅" not in said
    assert all(part in said for part in (red.memory_id[:8], blue.memory_id[:8], "red bike", "blue bike"))
    assert stamps.memory_id[:8] not in said
    assert await _left(svc) == {red.memory_id, blue.memory_id, stamps.memory_id}
    assert "✅" in await ask("Blue Bike")
    assert await _left(svc) == {red.memory_id, stamps.memory_id}
