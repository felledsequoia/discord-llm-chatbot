import os
import signal
import tempfile
from pathlib import Path
from unittest.mock import Mock

import dotenv
import pytest

TEST_LIMIT_S = 120  # all tests together take about 70 s

# Tests also get run in the folder where the bot lives. There they took its keys and settings from
# .env, put test data into its profiles and its list of models, and opened the store with its
# memories. So they get neither the file nor those folders. This has to come before the first import
# of the bot, which reads both. [SFT]
_BOT_ENV = (Path(__file__).parent.parent / ".env").resolve()
_load_dotenv = dotenv.load_dotenv
_data = tempfile.TemporaryDirectory(prefix="bot-tests-")  # deleted when the tests are done


def _load_any_other_dotenv(dotenv_path=None, *args, **kwargs) -> bool:
    if dotenv_path is None or Path(dotenv_path).resolve() == _BOT_ENV:
        return False
    return _load_dotenv(dotenv_path, *args, **kwargs)


dotenv.load_dotenv = _load_any_other_dotenv
for _setting, _place in {
    "USER_PROFILE_DIR": "user_profiles",
    "SERVER_PROFILE_DIR": "server_profiles",
    "VISION_DATA_DIR": "vision_data",
    "TEXT_DISCOVERY_CACHE_PATH": "vision_data/free_text_models.json",
    "VISION_DISCOVERY_CACHE_PATH": "vision_data/free_vision_models.json",
    "VISION_DISCOVERY_QUARANTINE_PATH": "vision_data/vision_model_quarantine.json",
    "RAG_DB_PATH": "chroma_db",
    "PERSISTENT_MEMORY_SQLITE_PATH": "memory.db",
    "VIDEO_CACHE_DIR": "video_audio",
}.items():
    os.environ[_setting] = str(Path(_data.name) / _place)


@pytest.fixture(autouse=True)
def _fail_a_hung_test_by_name():
    """A hung test fails, and the rest still run. It used to hold CI without a hint which test it was. [REH]"""

    def give_up(_signum, _frame) -> None:
        pytest.fail(f"still running after {TEST_LIMIT_S} s")

    previous = signal.signal(signal.SIGALRM, give_up)
    signal.alarm(TEST_LIMIT_S)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


@pytest.fixture(autouse=True)
def _no_speech_process(monkeypatch):
    """Every download of a video wakes it, and it would fetch 660 MB of models. [PA]"""
    from bot.stt_pipeline.helper import speech

    monkeypatch.setattr(speech, "wake", lambda: None)


@pytest.fixture
def upgrade_manager():
    from bot.commands.image_upgrade_commands import ImageUpgradeManager

    bot = Mock()
    bot.config = {
        "IMAGE_UPGRADE_REACTIONS": "🖼️,🔎,🏷️,🧠,↩️",
        "VISION_CAPTION_STYLE": "neutral",
    }
    bot.logger = Mock()
    bot.get_channel = Mock(return_value=Mock())
    return ImageUpgradeManager(bot)


@pytest.fixture(autouse=True)
def _disable_vision_auto_discovery(monkeypatch):
    """Keep the OpenRouter vision-model discovery cache out of unrelated tests.

    The discovery ladder reads a real on-disk cache (vision_data/), which would
    otherwise make ladder-shaped assertions depend on whatever OpenRouter listed
    the last time the bot ran. Tests that exercise discovery re-enable it.
    """
    monkeypatch.setenv("VISION_AUTO_DISCOVERY", "0")
    # Belt and braces: never let a test fire a live OpenRouter liveness probe.
    monkeypatch.setenv("VISION_DISCOVERY_PROBE", "0")


@pytest.fixture(autouse=True)
def _disable_camofox_tier_d(monkeypatch):
    """Web-extraction tier D drives the real camofox browser; keep it out of unrelated tests.

    tests/test_camofox_solver.py re-enables it explicitly.
    """
    monkeypatch.setenv("WEBEX_ENABLE_TIER_D", "0")


@pytest.fixture(autouse=True)
def _forget_failing_models(monkeypatch):
    """The bot skips a model that hung or is gone, for as long as the process lives: here, in the next tests too."""
    monkeypatch.setattr("bot.enhanced_retry._retry_manager.circuit_breakers", {})


@pytest.fixture(autouse=True)
def _keep_the_word_model_out(monkeypatch):
    """Memory search compares meanings with a local model: seconds to load, and a download on a fresh machine."""

    def refuse():
        raise RuntimeError("no word model in tests")

    monkeypatch.setattr("bot.memory.scoring._embedder", refuse)


@pytest.fixture
async def live_bot(monkeypatch, tmp_path):
    """The real bot, with only Discord, the model and the network faked."""
    from tests.live_bot import running

    async with running(monkeypatch, tmp_path) as live:
        yield live
