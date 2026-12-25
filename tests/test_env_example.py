"""Every setting does something, and what the owner sets reaches the code."""

import ast
import re
from pathlib import Path

import pytest

from bot.config._base import _build_config
from bot.discord_message_link import link_budget

ROOT = Path(__file__).resolve().parents[1]
LOADER = ROOT / "bot" / "config" / "_base.py"

ASKS_CONFIG = re.compile(r"((^|[._])(config|cfg)|load_config\(\))\.get$")
PAID = {"NOVITA_API_KEY", "TOGETHER_API_KEY", "VISION_API_KEY_TOGETHER"}  # picture services that would start to cost money


def _documented() -> set[str]:
    return set(re.findall(r"^#?\s?([A-Z][A-Z0-9_]{2,})=", (ROOT / ".env.example").read_text(encoding="utf-8"), re.MULTILINE))


def _loaded(value: str | None = None) -> dict:
    """The config when every setting has ``value``, or when none is set."""
    return _build_config(lambda _name, default=None: default if value is None else value)


def _names_in(path: Path) -> set[str]:
    """Setting names in the strings of the code. Docstrings do not count."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skipped = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    if path == LOADER:
        loading = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_build_config")
        skipped |= {id(node) for node in ast.walk(loading)}
    texts = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skipped]
    names = {name for text in texts for name in re.findall(r"[A-Z][A-Z0-9_]+", text)}
    if any(re.fullmatch(r"_[A-Z_]+", text) for text in texts):  # f"{kind}_ENABLED": this file puts names together
        names |= {f"{start}_{end}" for start in names for end in names}
    return names


def _asked() -> dict[str, str]:
    """Settings the code takes from the config and not from the environment, with a place that asks."""
    asked, code = {}, ""
    for path in (ROOT / "bot").rglob("*.py"):
        if path.name == "http_client.py":  # its config is the environment
            continue
        code += (source := path.read_text(encoding="utf-8"))
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) and ASKS_CONFIG.search(ast.unparse(node.func)):
                asked[node.args[0].value] = f"{path.name}:{node.lineno}"
    direct = set(re.findall(r'(?:getenv|environ\.get)\(\s*"(\w+)"', code))
    return {name: place for name, place in asked.items() if re.fullmatch(r"[A-Z][A-Z0-9_]+", str(name)) and name not in direct | PAID}


def test_every_setting_is_read_somewhere() -> None:
    """The spending limits for pictures stood here for months, and nothing read them."""
    code = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "bot").rglob("*.py"))
    assert _documented()
    assert sorted(_documented() - set(re.findall(r"[A-Z][A-Z0-9_]+", code))) == []


def test_nothing_is_loaded_for_nobody() -> None:
    """The loader names every setting it loads, so the test above took 72 settings without a reader for real ones."""
    read = set().union(*map(_names_in, (ROOT / "bot").rglob("*.py")))
    assert sorted(set(_loaded()) - read) == []


def test_the_loader_knows_every_setting_the_code_asks_for() -> None:
    """Others are ignored without a word, whatever the owner sets. It was so for 39 names, 4 of them in the example file."""
    known = set(_loaded("7")) | set(_loaded("true"))
    assert {name: place for name, place in _asked().items() if name not in known} == {}


@pytest.mark.parametrize(("text", "values"), [("7", [7, 7]), ("0", [False]), ("off", [False]), ("0,5", []), ("nan", [])])
def test_a_setting_counts_only_as_what_it_is(text, values) -> None:
    """Zero hours between two clean-ups is a loop that never rests; "off" for them is a slip of the pen."""
    config = _loaded(text)
    assert [config[name] for name in ("CLEANUP_INTERVAL_HOURS", "DISCORD_LINK_TIMEOUT_S", "TTS_ENABLE") if name in config] == values


def test_the_owners_limits_for_linked_messages_count() -> None:
    assert link_budget(_build_config({"DISCORD_LINK_TIMEOUT_S": "2.5", "DISCORD_LINK_MAX_CHARS": "300"}.get)) == (2.5, 300)


def test_a_typo_in_a_number_does_not_stop_the_bot() -> None:
    config = _loaded("0,5 please")
    assert config["OWNER_IDS"] == [0]
    assert (config["AMBIENT_REPLY_PROBABILITY"], config["AMBIENT_REACT_PROBABILITY"], config["AMBIENT_REACT_TIMEOUT_S"]) == (0.002, 0.03, 45.0)
