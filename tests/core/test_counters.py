"""A counter with a wrong name or wrong labels counts nothing, and nobody notices."""

import ast
from pathlib import Path

BOT = Path("bot")


def _calls(tree: ast.AST, name: str) -> list[ast.Call]:
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == name]


def _defined() -> dict[str, set[str]]:
    calls = _calls(ast.parse((BOT / "core/bot.py").read_text()), "define_counter")
    return {call.args[0].value: next((set(ast.literal_eval(word.value)) for word in call.keywords if word.arg == "labels"), set()) for call in calls}


def _labels(call: ast.Call) -> set[str] | None:
    """The labels of one use. None when they are worked out at run time."""
    given = call.args[1] if len(call.args) > 1 else ast.Constant(None)
    if isinstance(given, ast.Dict):
        return {key.value for key in given.keys}
    return set() if isinstance(given, ast.Constant) else None


def test_every_counter_is_defined_with_the_labels_it_is_given() -> None:
    defined = _defined()
    used = [(call.args[0].value, _labels(call), f"{path}:{call.lineno}") for path in BOT.rglob("*.py") for call in _calls(ast.parse(path.read_text()), "_metric_inc") if isinstance(call.args[0], ast.Constant)]
    assert len(used) > 50
    assert [use for use in used if use[0] not in defined or use[1] not in (None, defined[use[0]])] == []
    assert defined.keys() - {name for name, _, _ in used} == set()
