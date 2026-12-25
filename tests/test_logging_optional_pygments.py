from __future__ import annotations

import builtins
import logging

from bot.utils import logging as bot_logging
from bot.utils.logging import init_logging


def test_init_logging_disables_rich_tracebacks_when_pygments_missing(monkeypatch) -> None:
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name.startswith("pygments"):
            msg = "No module named 'pygments'"
            raise ModuleNotFoundError(msg)
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    init_logging()


def test_a_crash_writes_no_keys_into_the_log(monkeypatch, capsys, tmp_path) -> None:
    """`config` is a local variable in many places, and tracebacks used to print those: live keys ended up in bot.log."""
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", list(root.handlers))
    monkeypatch.setattr(root, "level", root.level)
    monkeypatch.setenv("LOG_JSONL_PATH", str(tmp_path / "bot.jsonl"))
    init_logging()

    def crash(config: dict[str, str]) -> None:
        raise RuntimeError(f"broken with {len(config)} setting")

    try:
        crash({"DISCORD_TOKEN": "-".join(("not", "a", "real", "token"))})
    except RuntimeError:
        logging.getLogger("bot.test").exception("it broke")
    bot_logging._queue_listener.stop()
    printed = capsys.readouterr().out
    assert "broken with 1 setting" in printed
    assert "not-a-real-token" not in printed
    assert not any(getattr(handler, "tracebacks_show_locals", False) for handler in bot_logging._queue_listener.handlers)
