"""!rag against the real search classes, so a renamed method or argument fails here. [REH]"""

from __future__ import annotations

import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec, patch

import pytest

import bot.commands.rag_commands as rag_module
from bot.commands.rag_commands import RAGCommands
from bot.rag.bootstrap import RAGBootstrap
from bot.rag.chroma_backend import ChromaRAGBackend
from bot.rag.hybrid_search import HybridRAGSearch, HybridSearchResult


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.setenv("ENABLE_RAG", "true")
    engine = HybridRAGSearch()
    engine._initialized = True
    engine.rag_backend = create_autospec(ChromaRAGBackend, instance=True)
    engine.rag_backend.get_collection_stats.return_value = {"total_chunks": 7, "embedding_model": "mini-model"}
    engine.bootstrap = create_autospec(RAGBootstrap, instance=True)
    engine.bootstrap.bootstrap_knowledge_base.return_value = {
        "files_processed": 2,
        "files_skipped": 3,
        "total_chunks": 9,
        "errors": ["broken.pdf: no text"],
    }
    return engine


async def run(engine, name: str | None, *args, **kwargs) -> str:
    """Run one subcommand and return everything it posted."""
    with patch.object(rag_module, "get_hybrid_search", AsyncMock(return_value=engine)):
        cog = RAGCommands(SimpleNamespace(config={}))
        ctx = SimpleNamespace(send=AsyncMock())
        command = cog.rag_group.get_command(name) if name else cog.rag_group
        await command.callback(cog, ctx, *args, **kwargs)
        await cog._init_task
    posted = []
    for call in ctx.send.await_args_list:
        embed = call.kwargs.get("embed")
        posted += [call.args[0], embed and str(embed.to_dict())]
    return "\n".join(filter(None, posted))


async def test_status_shows_what_it_holds(engine) -> None:
    said = await run(engine, "status")
    assert "mini-model" in said
    assert "'value': '7'" in said
    assert "Error" not in said


async def test_search_shows_the_hits(engine) -> None:
    hit = HybridSearchResult(title="Capital", snippet="the passage", source="kb", score=0.91, search_type="vector")
    with patch.object(engine, "search", autospec=True, return_value=[hit]):
        said = await run(engine, "search", query="surplus value")
    assert "Capital (0.91)" in said
    assert "the passage" in said


async def test_scan_reads_the_folder_and_reports_broken_files(engine) -> None:
    said = await run(engine, "bootstrap", "--force")
    engine.bootstrap.bootstrap_knowledge_base.assert_awaited_once_with(force_refresh=True)
    assert "Read 2 files (9 chunks), 3 unchanged." in said
    assert "broken.pdf: no text" in said


async def test_it_says_so_when_the_knowledge_base_is_off(engine) -> None:
    engine.rag_backend = None
    assert "ENABLE_RAG" in await run(engine, "search", query="x")


async def test_the_help_lists_only_commands_that_exist(engine) -> None:
    listed = re.findall(r"`!rag (\w+)", await run(engine, None))
    assert listed == ["status", "search", "scan", "wipe"]
    assert all(RAGCommands.rag_group.get_command(name) for name in listed)


async def test_a_scan_after_a_wipe_reads_every_file_again(engine, tmp_path) -> None:
    """The list of known files survived a wipe, so everything was skipped as unchanged."""
    engine.bootstrap.version_file = tmp_path / "versions.json"
    engine.bootstrap.version_file.write_text("{}")
    assert await engine.wipe_collection()
    assert not engine.bootstrap.version_file.exists()
