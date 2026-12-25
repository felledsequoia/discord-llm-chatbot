"""What a fresh checkout needs to start: settings, prompt files, models, picture detection."""

from unittest.mock import MagicMock

from bot.config import load_config, validate_prompt_files, validate_required_env
from bot.events import get_image_urls, has_image_attachments


def test_env_and_model_integration(monkeypatch) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "test-token")
    monkeypatch.setenv("PROMPT_FILE", "prompts/grok.txt")
    monkeypatch.setenv("VL_PROMPT_FILE", "prompts/vl-prompt.txt")
    monkeypatch.setenv("OPENAI_TEXT_MODEL", "some/text-model")
    monkeypatch.setenv("VL_MODEL", "some/vision-model")

    monkeypatch.setattr("bot.config._base._config_cache", None)  # another test may have filled it
    config = load_config()
    validate_required_env()
    validate_prompt_files()
    assert config["OPENAI_TEXT_MODEL"]
    assert config["VL_MODEL"]

    picture = MagicMock(filename="test.png", url="https://example.com/test.png")
    with_picture = MagicMock(attachments=[picture])
    assert has_image_attachments(with_picture) is True
    assert has_image_attachments(MagicMock(attachments=[])) is False
    assert get_image_urls(with_picture) == ["https://example.com/test.png"]
