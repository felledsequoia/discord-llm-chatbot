"""No credential may reach the log file, the console or the dashboard. [SFT]"""

import contextlib
import logging
import re
from pathlib import Path
from urllib.parse import quote

import pytest

from bot import config_reload
from bot.core import cli
from bot.utils import logging as bot_logging

SECRETS = {
    "OPENAI_API_KEY": "madeup-openai-1234567890",
    "HF_TOKEN": "madeup-hf-1234567890",
    "SIGHTENGINE_API_SECRET": "madeup-sight-1234567890",
    "SCREENSHOT_API_COOKIES": "session=madeup/cookie+1234567890",
    "BRAND_NEW_PROVIDER_API_KEY": "madeup-new-1234567890",
}


@pytest.fixture(autouse=True)
def _made_up_secrets(monkeypatch):
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(bot_logging, "_secret_values", None)


@pytest.fixture
def log_file(monkeypatch, tmp_path):
    """The real logging setup, writing to a file of its own."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    monkeypatch.setenv("LOG_JSONL_PATH", str(tmp_path / "bot.jsonl"))
    monkeypatch.setattr(bot_logging, "_queue_listener", None)
    bot_logging.init_logging()
    yield tmp_path / "bot.jsonl"
    with contextlib.suppress(AttributeError):  # already stopped
        bot_logging._queue_listener.stop()
    root.handlers[:] = handlers
    root.setLevel(level)


def _log_everywhere(value: str) -> int:
    """Log one value in every way the bot does. Returns how many lines that makes."""
    log = logging.getLogger("bot.probe")
    log.info(f"text {value}")
    log.info("argument %s", value)
    log.info("address https://api.example.com/?key=%s", quote(value, safe=""))
    log.info("fields", extra={"event": value, "detail": {"url": value, "list": [{"deep": value}]}})
    log.info("detail as text", extra={"detail": f"?key={value}"})
    try:
        raise RuntimeError(f"401 for {value}")
    except RuntimeError:
        log.exception("with its traceback")
    return 6


def test_no_secret_reaches_the_log_file_or_the_console(log_file, capsys) -> None:
    lines = sum(_log_everywhere(value) for value in SECRETS.values())
    bot_logging._queue_listener.stop()  # writes what is still waiting
    written = [line for line in log_file.read_text().splitlines() if "bot.probe" in line]
    console = re.sub(r"\s", "", capsys.readouterr().out)
    assert len(written) == lines
    assert all("[REDACTED]" in line for line in written)
    for value in SECRETS.values():
        for form in (value, quote(value, safe="")):
            assert form not in "".join(written)
            assert form not in console


def test_the_data_of_the_caller_stays_as_it_is() -> None:
    headers = {"authorization": "Bearer abc", "accept": "json", "key": SECRETS["HF_TOKEN"]}
    record = logging.makeLogRecord({"msg": "request", "detail": headers})
    assert bot_logging.SensitiveDataFilter().filter(record)
    assert record.detail == {"authorization": "[REDACTED]", "accept": "json", "key": "[REDACTED]"}
    assert headers == {"authorization": "Bearer abc", "accept": "json", "key": SECRETS["HF_TOKEN"]}


def test_a_line_that_cannot_be_formatted_does_not_stop_logging() -> None:
    record = logging.makeLogRecord({"msg": "%d items", "args": ("many",)})
    assert bot_logging.SensitiveDataFilter().filter(record)


def test_a_key_changed_while_the_bot_runs_is_covered(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(config_reload, "_env_loaded_values_by_path", {})
    env = tmp_path / ".env"
    for value in ("madeup-first-123", "madeup-second-456"):
        env.write_text(f"HF_TOKEN={value}\n")
        config_reload._sync_dotenv_file(env)
        assert bot_logging.redact_sensitive_values(f"key {value}") == "key [REDACTED]"


def test_a_secret_that_starts_like_another_leaves_nothing_behind(monkeypatch) -> None:
    monkeypatch.setenv("HF_TOKEN", SECRETS["OPENAI_API_KEY"] + "-and-more")
    assert bot_logging.redact_sensitive_values(f"key {SECRETS['OPENAI_API_KEY']}-and-more") == "key [REDACTED]"


def test_a_placeholder_does_not_blank_out_ordinary_words(monkeypatch) -> None:
    monkeypatch.setenv("HF_TOKEN", "none")
    assert bot_logging.redact_sensitive_values("none of them") == "none of them"


def test_every_credential_in_the_example_settings_is_known() -> None:
    names = set(re.findall(r"^\s*#?\s*([A-Z][A-Z0-9_]+)=", Path(".env.example").read_text(), re.MULTILINE))
    looks_secret = {name for name in names if re.search(r"KEY|TOKEN|SECRET|PASS|COOKIE|BEARER|CREDENTIAL", name)}
    not_secret = {"RAG_KEYWORD_WEIGHT", "RAG_MAX_KEYWORD_RESULTS", "TOKENIZERS_PARALLELISM", "VISION_EDIT_INTENT_KEYWORDS"}
    assert {name for name in looks_secret if not bot_logging.is_secret_name(name)} <= not_secret


def test_the_config_check_and_a_reload_show_no_credential(monkeypatch, caplog) -> None:
    config = {"CAMOFOX_ADMIN_KEY": "madeup", "HF_TOKEN": "", "MAX_RESPONSE_TOKENS": 5}
    assert config_reload._redact_sensitive_values(config) == {"CAMOFOX_ADMIN_KEY": "[REDACTED]", "HF_TOKEN": "", "MAX_RESPONSE_TOKENS": 5}
    monkeypatch.setattr(cli, "load_config", lambda: config)
    monkeypatch.setattr(cli, "validate_required_env", lambda: None)
    with caplog.at_level("INFO"):
        cli.validate_configuration_only()
    assert "CAMOFOX_ADMIN_KEY" in caplog.text
    assert "madeup" not in caplog.text
