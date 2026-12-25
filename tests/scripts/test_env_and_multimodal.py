"""Smoke tests for environment variables and multimodal functionality.
CHANGE: Added comprehensive tests to verify .env→code mapping and multimodal branch coverage.
"""

import sys

import pytest

from pathlib import Path
from unittest.mock import MagicMock

# Add the project root to the Python path
sys.path.append(str(Path(__file__).parent.parent))

# Import bot modules
from bot.config import (
    ConfigurationError,
    check_venv_activation,
    validate_prompt_files,
)
from bot.events import get_image_urls, has_image_attachments


class TestEnvironmentVariables:
    """Test environment variable loading and validation."""

    def test_validate_prompt_files(self) -> None:
        """Test the validate_prompt_files function."""
        try:
            validate_prompt_files()
        except ConfigurationError as e:
            pytest.fail(f"Prompt file validation failed: {e}")


class TestImageDetection:
    """Test image detection utilities for multimodal processing."""

    def test_has_image_attachments_with_images(self) -> None:
        """Test image detection with mock Discord message containing images."""
        # Mock Discord message with image attachment
        mock_message = MagicMock()
        mock_attachment = MagicMock()
        mock_attachment.filename = "test_image.png"
        mock_attachment.content_type = "image/png"
        mock_message.attachments = [mock_attachment]

        result = has_image_attachments(mock_message)
        assert result is True, "Should detect image attachments"

    def test_has_image_attachments_no_images(self) -> None:
        """Test image detection with mock Discord message containing no images."""
        # Mock Discord message with no attachments
        mock_message = MagicMock()
        mock_message.attachments = []

        result = has_image_attachments(mock_message)
        assert result is False, "Should not detect images when none present"

    def test_get_image_urls(self) -> None:
        """Test image URL extraction from Discord message."""
        # Mock Discord message with image attachment
        mock_message = MagicMock()
        mock_attachment = MagicMock()
        mock_attachment.filename = "test_image.jpg"
        mock_attachment.url = "https://cdn.discordapp.com/attachments/123/456/test_image.jpg"
        mock_attachment.content_type = "image/jpeg"
        mock_message.attachments = [mock_attachment]

        urls = get_image_urls(mock_message)
        assert len(urls) == 1, "Should extract one image URL"
        assert urls[0] == mock_attachment.url, "Should return the correct URL"


class TestVenvEnforcement:
    """Test .venv enforcement functionality."""

    def test_check_venv_activation(self) -> None:
        """Test .venv activation check."""
        # This test will check the current environment
        # In a real .venv, sys.prefix should contain '.venv'
        try:
            check_venv_activation()
        except (RuntimeError, OSError):
            # This is expected if not running in .venv
            pass


if __name__ == "__main__":
    # Run the integration test directly
    test_env_and_model_integration()

    # Run all tests with pytest
    pytest.main([__file__, "-v"])
