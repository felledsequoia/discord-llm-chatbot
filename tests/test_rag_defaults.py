from importlib import reload
from unittest.mock import AsyncMock

from bot.rag import hybrid_search
from bot.rag.config import load_rag_config
from bot.rag.vector_schema import HybridSearchConfig


def test_rag_background_indexing_default_true(monkeypatch) -> None:
    # Ensure the environment is clean for RAG flags
    for key in [
        "RAG_BACKGROUND_INDEXING",
        "RAG_EAGER_VECTOR_LOAD",
    ]:
        monkeypatch.delenv(key, raising=False)

    # Import after environment cleanup
    import bot.rag.config as rag_config

    reload(rag_config)

    cfg = rag_config.reload_rag_config()
    assert cfg.background_indexing is True


async def test_the_bot_searches_with_the_settings(monkeypatch) -> None:
    """The bot built its search with nothing but defaults: no RAG_* setting did anything."""
    for name, value in {"RAG_DB_PATH": "data/index", "RAG_KB_PATH": "library", "RAG_MAX_VECTOR_RESULTS": "9"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("bot.rag.config._rag_config", None)  # read them again
    monkeypatch.setattr(hybrid_search, "_hybrid_search", None)
    monkeypatch.setattr(hybrid_search.HybridRAGSearch, "initialize", AsyncMock())
    search = await hybrid_search.get_hybrid_search()
    assert (search.db_path, search.kb_path, search.config.max_vector_results) == ("data/index", "library", 9)


def test_unset_settings_mean_what_the_code_says(monkeypatch) -> None:
    for name in ("RAG_VECTOR_CONFIDENCE_THRESHOLD", "RAG_MAX_VECTOR_RESULTS", "RAG_CHUNK_SIZE"):
        monkeypatch.delenv(name, raising=False)
    assert load_rag_config() == HybridSearchConfig()
