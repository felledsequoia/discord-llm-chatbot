"""LOW_RESOURCE_MODE picks the smaller defaults, the ones its guide promises."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from bot.config import _base

GUIDE = Path(__file__).parents[1] / "docs" / "LOW_RESOURCE_MODE.md"
ROW = re.compile(r"^\| `(\w+)` \| (.+?) \| (.+?) \|$", re.MULTILINE)
UNITS = {"MB": 1024 * 1024, "KiB": 1024}
LOAD = """
import json, sys
from bot.config._base import _build_config
config = _build_config(lambda _name, default=None: default)
print(json.dumps({name: config.get(name) for name in sys.argv[1:]}))
"""


def _value(cell: str) -> bool | float:
    if cell in ("True", "False"):
        return cell == "True"
    number, _, unit = cell.partition(" ")
    return float(number) * UNITS.get(unit, 1)


@pytest.mark.parametrize("low", [False, True])
def test_defaults_are_the_documented_ones(low) -> None:
    """In a fresh process: some of them are fixed when the config is imported."""
    rows = ROW.findall(GUIDE.read_text(encoding="utf-8"))
    promised = {name: _value(small if low else normal) for name, normal, small in rows}
    assert promised["DISCORD_MESSAGE_CACHE_MAX"] == (64 if low else 5000)
    environment = {name: value for name, value in os.environ.items() if name not in promised} | {"LOW_RESOURCE_MODE": str(low)}
    answer = subprocess.run([sys.executable, "-c", LOAD, *promised], env=environment, cwd=GUIDE.parents[1], capture_output=True, text=True, check=True)
    assert json.loads(answer.stdout) == promised


def test_one_item_at_a_time_when_resources_are_low(monkeypatch) -> None:
    """The mode set MULTIMODAL_CONCURRENCY, and the router asked for another name: always four at once."""
    from bot.router import Router

    monkeypatch.delenv("MULTIMODAL_MAX_CONCURRENCY", raising=False)
    router = Router.__new__(Router)
    at_once = []
    for low in (False, True):
        monkeypatch.setattr(_base, "_low_resource_mode_env", low)
        router.config = _base._build_config(lambda _name, default=None: default)
        at_once.append(router._multimodal_max_concurrency())
    assert at_once == [4, 1]
