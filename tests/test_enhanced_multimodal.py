"""Comprehensive test suite for enhanced multimodal processing with provider fallback,
circuit breaker, per-item budget enforcement, and spam prevention.
"""

import asyncio

import pytest

from typing import Never
from unittest.mock import Mock, patch

from bot.enhanced_retry import EnhancedRetryManager, ProviderConfig
from bot.metrics.null_metrics import NoopMetrics
from bot.rag.embedding_interface import create_embedding_model, is_rag_legacy_mode

# Import the modules we're testing
from bot.router import Router


@pytest.fixture
def mock_bot():
    """Create a mock Discord bot."""
    bot = Mock()
    bot.config = Mock()
    bot.tts_manager = Mock()
    bot.loop = asyncio.get_event_loop()
    bot.user = Mock()
    bot.user.id = 12345

    # Use NoopMetrics to test metrics interface
    bot.metrics = NoopMetrics()

    return bot


@pytest.fixture
def router(mock_bot):
    """Create a router instance for testing."""
    return Router(mock_bot)


@pytest.fixture
def retry_manager():
    """Create a retry manager instance for testing."""
    return EnhancedRetryManager()


class TestEnhancedRetrySystem:
    """Test the enhanced retry system with provider fallback and circuit breaker."""

    @pytest.mark.asyncio
    async def test_provider_fallback_success(self, retry_manager) -> None:
        """Test successful fallback to secondary provider."""
        call_count = 0

        def create_coro_factory(provider_config: ProviderConfig):
            async def coro() -> str:
                nonlocal call_count
                call_count += 1

                # First provider fails twice, second succeeds
                if provider_config.name == "openrouter" and provider_config.model == "moonshotai/kimi-vl-a3b-thinking:free":
                    msg = "502 Bad Gateway - Provider returned error"
                    raise Exception(msg)
                if provider_config.name == "openrouter" and provider_config.model == "openai/gpt-4o-mini":
                    return "Success with fallback provider"
                msg = "Unexpected provider"
                raise Exception(msg)

            return coro

        result = await retry_manager.run_with_fallback(modality="vision", coro_factory=create_coro_factory, per_item_budget=30.0)

        assert result.success is True
        assert result.fallback_occurred is True
        assert "Success with fallback provider" in result.result
        assert result.provider_used == "openrouter:openai/gpt-4o-mini"
        assert call_count >= 2  # At least one failure + one success

    @pytest.mark.asyncio
    async def test_circuit_breaker_opens(self, retry_manager) -> None:
        """Test that circuit breaker opens after repeated failures."""
        failure_count = 0

        def create_coro_factory(provider_config: ProviderConfig):
            async def coro() -> Never:
                nonlocal failure_count
                failure_count += 1
                msg = "502 Bad Gateway"
                raise Exception(msg)

            return coro

        # First call should exhaust all providers
        result1 = await retry_manager.run_with_fallback(modality="vision", coro_factory=create_coro_factory, per_item_budget=30.0)

        assert result1.success is False
        initial_failures = failure_count

        # Second call should skip circuit-broken providers
        result2 = await retry_manager.run_with_fallback(modality="vision", coro_factory=create_coro_factory, per_item_budget=30.0)

        assert result2.success is False
        # Should have fewer attempts due to circuit breaker
        assert failure_count < initial_failures * 2

    @pytest.mark.asyncio
    async def test_non_retryable_error_fast_fail(self, retry_manager) -> None:
        """Test that non-retryable errors fail fast."""
        call_count = 0

        def create_coro_factory(provider_config: ProviderConfig):
            async def coro() -> Never:
                nonlocal call_count
                call_count += 1
                msg = "401 Unauthorized"
                raise Exception(msg)  # Non-retryable

            return coro

        result = await retry_manager.run_with_fallback(modality="vision", coro_factory=create_coro_factory, per_item_budget=30.0)

        assert result.success is False
        # Should fail fast with minimal attempts
        assert call_count <= len(retry_manager.provider_configs["vision"])


class TestMetricsInterface:
    """Test that metrics interface never throws exceptions."""

    @pytest.mark.asyncio
    async def test_router_metrics_never_throw(self, router) -> None:
        """Test that router metrics calls never throw exceptions."""
        # Test with NoopMetrics (should never throw)
        router._metric_inc("test_metric", {"key": "value"})

        # Test with broken metrics object
        router.bot.metrics = Mock()
        router.bot.metrics.increment = Mock(side_effect=Exception("Metrics broken"))
        router.bot.metrics.inc = Mock(side_effect=Exception("Metrics broken"))

        # Should not raise exception
        router._metric_inc("test_metric", {"key": "value"})

        # Test with metrics object missing methods
        router.bot.metrics = Mock(spec=[])  # Empty spec = no methods
        router._metric_inc("test_metric", {"key": "value"})

        assert True  # Should reach here without exceptions


class TestRAGMisconfigSuppression:
    """Test that RAG misconfig warnings are suppressed after first occurrence."""

    def test_rag_misconfig_warn_once(self) -> None:
        """Test that RAG misconfig warning appears only once."""
        # Reset global state
        import bot.rag.embedding_interface as embedding_module

        embedding_module._rag_misconfig_warned = False
        embedding_module._rag_legacy_mode = False

        with patch("bot.rag.embedding_interface.logger") as mock_logger:
            # First call should warn
            result1 = create_embedding_model("unknown_model_type")
            assert result1 is None
            assert is_rag_legacy_mode() is True
            mock_logger.warning.assert_called_once()

            # Second call should not warn again
            mock_logger.reset_mock()
            result2 = create_embedding_model("unknown_model_type")
            assert result2 is None
            assert is_rag_legacy_mode() is True
            mock_logger.warning.assert_not_called()  # No additional warning

    def test_rag_legacy_mode_persistence(self) -> None:
        """Test that RAG legacy mode persists across calls."""
        # Reset global state
        import bot.rag.embedding_interface as embedding_module

        embedding_module._rag_misconfig_warned = False
        embedding_module._rag_legacy_mode = False

        # Trigger misconfig
        create_embedding_model("invalid_type")
        assert is_rag_legacy_mode() is True

        # Should remain in legacy mode
        assert is_rag_legacy_mode() is True

        # Valid model types should still work
        with patch("bot.rag.embedding_interface.SentenceTransformerEmbedding"):
            result = create_embedding_model("sentence-transformers")
            assert result is not None


class TestProviderConfiguration:
    """Test provider configuration and fallback ladder."""

    def test_provider_config_loading(self, retry_manager) -> None:
        """Test that provider configurations are loaded correctly."""
        vision_providers = retry_manager.provider_configs.get("vision", [])
        text_providers = retry_manager.provider_configs.get("text", [])

        assert len(vision_providers) > 0, "No vision providers configured"
        assert len(text_providers) > 0, "No text providers configured"

        # Check that providers have required fields
        for provider in vision_providers:
            assert hasattr(provider, "name")
            assert hasattr(provider, "model")
            assert hasattr(provider, "timeout")
            assert provider.timeout > 0

    def test_circuit_breaker_state_management(self, retry_manager) -> None:
        """Test circuit breaker state management."""
        provider_key = "test_provider:test_model"

        # Initially healthy
        assert retry_manager._is_provider_available(provider_key) is True

        # Record failures
        for _ in range(3):
            retry_manager._record_failure(provider_key)

        # Should be circuit open
        assert retry_manager._is_provider_available(provider_key) is False

        # Record success should reset
        retry_manager._record_success(provider_key)
        assert retry_manager._is_provider_available(provider_key) is True


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
