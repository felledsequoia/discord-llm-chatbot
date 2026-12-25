"""Every module in bot/ can be reached from the way the bot is started.

Once 37 modules were kept, tested and documented, and nothing used them.
"""

import ast
from pathlib import Path

from bot.core.bot import COMMAND_COGS

ONLY_FOR_TYPES = {"bot.search.base"}
MODULES = {".".join(path.with_suffix("").parts).removesuffix(".__init__"): path for path in Path("bot").rglob("*.py")}


def _names(module: str) -> set[str]:
    """All that a module imports, and every string in it: some modules are loaded by name."""
    path = MODULES[module]
    package = module.split(".") if path.name == "__init__.py" else module.split(".")[:-1]
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            parents = package[: len(package) - node.level + 1] if node.level else []
            base = ".".join([*parents, *filter(None, [node.module])])
            names |= {base, *(f"{base}.{alias.name}" for alias in node.names)}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names |= {node.value, f"{'.'.join(package)}.{node.value}"}
    return names


def test_nothing_in_the_bot_is_left_unused() -> None:
    waiting = ["bot.main", "bot.__main__", *(f"bot.commands.{name}" for name, _ in COMMAND_COGS)]
    reached: set[str] = set()
    while waiting:
        module = waiting.pop()
        if module in reached or module not in MODULES:
            continue
        reached.add(module)
        waiting += [".".join(module.split(".")[:-1]), *_names(module)]
    assert MODULES.keys() - reached - ONLY_FOR_TYPES == set()
