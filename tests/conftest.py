import signal
from unittest.mock import Mock

import pytest

from bot.commands.image_upgrade_commands import ImageUpgradeManager

TEST_LIMIT_S = 120  # all tests together take about 70 s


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


@pytest.fixture
def upgrade_manager():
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
