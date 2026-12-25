from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from bot.command_parser import ParsedCommand
from bot.router import ResponseMessage, Router
from bot.types import Command


@pytest.fixture
def mock_bot():
    """Pytest fixture for a mock bot instance."""
    bot = MagicMock(name="LLMBot")
    bot.user = MagicMock(spec=discord.ClientUser)
    bot.user.id = 1234567890
    bot.config = MagicMock()
    bot.tts_manager = MagicMock()
    bot.loop = AsyncMock()
    return bot


@pytest.fixture
def mock_flows():
    """Pytest fixture for mock processing flows."""
    return {
        "process_text": AsyncMock(return_value="AI response text"),
        "process_attachments": AsyncMock(return_value="AI response for attachment"),
        "generate_tts": AsyncMock(return_value="/path/to/audio.wav"),
    }


@pytest.fixture
def router(mock_bot, mock_flows):
    """Pytest fixture for a Router instance with mocked flows."""
    return Router(bot=mock_bot, flow_overrides=mock_flows)


@pytest.mark.asyncio
async def test_dispatch_text_only_message(router, mock_bot, mock_flows) -> None:
    """Verify that a simple text message is dispatched to the text processor."""
    message = MagicMock(spec=discord.Message)
    message.id = 111
    message.content = "Hello bot"
    message.attachments = []
    message.author.id = 987

    # Mock parse_command to return a CHAT command
    with pytest.MonkeyPatch.context() as m:
        m.setattr(
            "bot.router.parse_command",
            MagicMock(return_value=ParsedCommand(command=Command.CHAT, cleaned_content="Hello bot")),
        )
        response = await router.dispatch_message(message)

    # Assert the correct flow was called and response is correct
    mock_flows["process_text"].assert_called_once_with("Hello bot")
    assert isinstance(response, ResponseMessage)
    assert response.text == "AI response text"
    assert response.audio_path is None


@pytest.mark.asyncio
async def test_dispatch_ping_command(router, mock_bot) -> None:
    """Verify that a !ping command is handled directly."""
    message = MagicMock(spec=discord.Message)
    message.id = 222

    with pytest.MonkeyPatch.context() as m:
        m.setattr(
            "bot.router.parse_command",
            MagicMock(return_value=ParsedCommand(command=Command.PING, cleaned_content="")),
        )
        response = await router.dispatch_message(message)

    assert isinstance(response, ResponseMessage)
    assert response.text == "Pong!"
    assert response.audio_path is None


@pytest.mark.asyncio
async def test_dispatch_tts_command(router, mock_bot, mock_flows) -> None:
    """Verify a TTS command is dispatched to the TTS generator."""
    message = MagicMock(spec=discord.Message)
    message.id = 333
    message.author.id = 987

    with pytest.MonkeyPatch.context() as m:
        m.setattr(
            "bot.router.parse_command",
            MagicMock(return_value=ParsedCommand(command=Command.SAY, cleaned_content="speak this")),
        )
        response = await router.dispatch_message(message)

    assert response is None, "Router should ignore SAY command and return None"
    mock_flows["generate_tts"].assert_not_called()


@pytest.mark.asyncio
async def test_dispatch_image_attachment(router, mock_bot, mock_flows) -> None:
    """Verify an image attachment is dispatched to the attachment processor."""
    message = MagicMock(spec=discord.Message)
    message.id = 444
    message.content = "what is this?"
    message.author.id = 987
    attachment = MagicMock(spec=discord.Attachment)
    attachment.content_type = "image/png"
    attachment.filename = "test_image.png"
    message.attachments = [attachment]

    with pytest.MonkeyPatch.context() as m:
        m.setattr(
            "bot.router.parse_command",
            MagicMock(return_value=ParsedCommand(command=Command.CHAT, cleaned_content="what is this?")),
        )
        response = await router.dispatch_message(message)

    mock_flows["process_attachments"].assert_called_once_with(message, "what is this?")
    assert isinstance(response, ResponseMessage)
    assert response.text == "AI response for attachment"
    assert response.audio_path is None
