"""A ping to everyone in every server cannot be taken back."""

import pytest

from bot.config import invalidate_config_cache
from tests.live_bot import DM

ALERT = "!alert @everyone back soon"


@pytest.fixture
def alerts(live_bot, monkeypatch):
    """The bot with alerts on. Settings given are the owner's."""

    def switch_on(**settings):
        for name, value in {"ALERT_ENABLE": "true", **settings}.items():
            monkeypatch.setenv(name, value)
        invalidate_config_cache()
        return live_bot

    monkeypatch.setattr("bot.core.confirm.CONFIRM_WAIT_S", 0.05)
    return switch_on


async def test_an_alert_to_everyone_waits_for_a_yes(alerts, monkeypatch) -> None:
    bot = alerts()
    answer = await bot.type(ALERT, where=DM)
    assert "pings everyone in 1 server" in answer
    assert "back soon" not in answer

    monkeypatch.setattr("bot.core.confirm.CONFIRM_WAIT_S", 5)
    assert "@everyone back soon" in await bot.type(ALERT, where=DM, then="yes")


async def test_other_alerts_go_out_at_once(alerts) -> None:
    answer = await alerts().type("!alert back soon", where=DM)
    assert "back soon" in answer
    assert "pings everyone" not in answer


@pytest.mark.parametrize("setting", ["ALERT_REQUIRE_CONFIRM_ON_EVERYONE", "ALERT_ALLOW_EVERYONE_MENTIONS"])
async def test_the_owner_can_switch_the_question_off(alerts, setting) -> None:
    """Without the first setting nobody is asked; without the second nobody is pinged."""
    answer = await alerts(**{setting: "false"}).type(ALERT, where=DM)
    assert "back soon" in answer
    assert "pings everyone" not in answer
