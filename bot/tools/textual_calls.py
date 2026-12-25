"""Tool calls a model wrote as plain text instead of using the tool API.
[REH][IV][SFT].

Some free models (nemotron, qwen-style templates) sometimes answer with the
call itself as text. Formats seen live::

    <function=web_search> <parameter=query> poland crime rate </parameter> </function>
    <function=web_search> <query>uk bmi stats</query> </function> </functions>
    <invoke name="web_search"><parameter name="query">q</parameter></invoke>
    <tool_call>{"name": "web_search", "arguments": {"query": "q"}}</tool_call>
    {"tool": "search", "query": "uk bmi stats"}
    <|tool_call>call:functions.get_price<|tool_call_separator|>{"symbol": "TSLA"}<|tool_call_separator|>
    web_search(query="uk bmi stats")

Sent as-is, that markup lands in Discord. This module finds those calls so the
caller can run them, and strips the markup from anything shown to users.
Only registered tool names are returned (after mapping a few invented
aliases); arguments still go through ``execute_tool`` validation like any
other call.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

MAX_TEXTUAL_CALLS = 3

# Names models invent for registered tools. [IV]
_ALIASES = {
    "search": "web_search",
    "search_web": "web_search",
    "websearch": "web_search",
    "google_search": "web_search",
    "browse": "read_webpage",
    "fetch_url": "read_webpage",
    "open_url": "read_webpage",
}

# <function=name> <parameter=key> value </parameter> ... </function>
_FUNCTION_RE = re.compile(r"<function=([A-Za-z_][\w.-]{0,63})>(.*?)(?:</function>|$)", re.DOTALL)
_PARAMETER_RE = re.compile(r"<parameter=([A-Za-z_]\w{0,63})>(.*?)(?:</parameter>|(?=<parameter=)|$)", re.DOTALL)
# <query>value</query> inside a <function=...> block.
_BARE_PARAM_RE = re.compile(r"<([A-Za-z_]\w{0,63})>(.*?)</\1>", re.DOTALL)
# <invoke name="name"> <parameter name="key">value</parameter> </invoke>
_INVOKE_RE = re.compile(r"<invoke\s+name=[\"']([A-Za-z_][\w.-]{0,63})[\"']\s*>(.*?)(?:</invoke>|$)", re.DOTALL)
_NAMED_PARAM_RE = re.compile(r"<parameter\s+name=[\"']([A-Za-z_]\w{0,63})[\"']\s*>(.*?)(?:</parameter>|$)", re.DOTALL)
# <tool_call>{"name": ..., "arguments": {...}}</tool_call>
_TOOL_CALL_JSON_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*(?:</tool_call>|$)", re.DOTALL)
# A whole line that is a JSON object naming a tool: {"tool": "search", ...}
_JSON_LINE_RE = re.compile(r"^[ \t]*(\{[^\n]*\"(?:tool|name|function)\"\s*:[^\n]*\})[ \t]*$", re.MULTILINE)
# <|tool_call>call:functions.name<|tool_call_separator|>{...}<|..., often with an invented result after it.
_TOKEN_CALL_RE = re.compile(r"<\|tool_call\W+(?:call:)?(?:functions\.)?([A-Za-z_]\w{0,63})[^{]{0,40}(\{.*?\})\s*(?=<\||$)", re.DOTALL)
# A whole message that is one Python-style call: web_search(query="...")
_PYTHON_CALL_RE = re.compile(r"\W*([a-z]+(?:_[a-z]+)+)\s*(\(.{0,500}\))\W*", re.DOTALL)
# Wrapper/stray tags that come with any style.
_STRAY_TAG_RE = re.compile(
    r"</?(?:invoke|functions|function_calls|tool_call|tool_calls)\b[^>]*>|</?parameter[^>]*>|</function>",
    re.IGNORECASE,
)
_JSON_NAME_KEYS = ("name", "tool", "function")
_JSON_ARG_KEYS = ("arguments", "parameters", "args", "input")


@dataclass(slots=True)
class TextualCall:
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


def _coerce(value: str) -> Any:
    """Parameter values arrive as text; numbers/JSON literals are decoded."""
    text = value.strip()
    if (text and text[0] in "[{0123456789-") or text in ("true", "false", "null"):
        try:
            return json.loads(text)
        except ValueError:
            pass
    return text


def _from_function_tags(content: str) -> list[TextualCall]:
    calls = []
    for match in _FUNCTION_RE.finditer(content):
        body = match.group(2)
        pairs = _PARAMETER_RE.findall(body) or _BARE_PARAM_RE.findall(body)
        calls.append(TextualCall(match.group(1), {key: _coerce(val) for key, val in pairs}))
    return calls


def _from_invoke_tags(content: str) -> list[TextualCall]:
    calls = []
    for match in _INVOKE_RE.finditer(content):
        pairs = _NAMED_PARAM_RE.findall(match.group(2))
        if pairs:  # an empty <invoke> only wraps a <function=...> block parsed above
            calls.append(TextualCall(match.group(1), {key: _coerce(val) for key, val in pairs}))
    return calls


def _call_from_json(data: Any) -> TextualCall | None:
    if not isinstance(data, dict):
        return None
    name = next((data[k] for k in _JSON_NAME_KEYS if isinstance(data.get(k), str)), None)
    if not name:
        return None
    args = next((data[k] for k in _JSON_ARG_KEYS if k in data), None)
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    if args is None:  # flat form: {"tool": "search", "query": "..."}
        args = {k: v for k, v in data.items() if k not in _JSON_NAME_KEYS}
    return TextualCall(name, args if isinstance(args, dict) else {})


def _from_json(pattern: re.Pattern[str], content: str) -> list[TextualCall]:
    calls = []
    for match in pattern.finditer(content):
        try:
            call = _call_from_json(json.loads(match.group(1)))
        except ValueError:
            continue
        if call:
            calls.append(call)
    return calls


def _from_python_call(content: str) -> list[TextualCall]:
    """The call when ``content`` is nothing but ``web_search(query="...")``. A lone value is the tool's first parameter."""
    from .registry import get_registry

    match = _PYTHON_CALL_RE.fullmatch(content)
    spec = get_registry().get(match.group(1)) if match else None
    if match is None or spec is None:
        return []
    try:
        call = ast.parse(f"f{match.group(2)}", mode="eval").body
        if not isinstance(call, ast.Call):
            return []
        arguments = dict(zip(spec.parameters.get("properties", {}), map(ast.literal_eval, call.args)))
        arguments |= {keyword.arg: ast.literal_eval(keyword.value) for keyword in call.keywords if keyword.arg}
    except (SyntaxError, ValueError):
        return []
    return [TextualCall(spec.name, arguments)]


def _is_bare_call(content: str) -> bool:
    """The whole message is a call of one of our tools, or only its name. [IV]"""
    from .registry import ALLOWED_TOOL_NAMES

    return content.strip(" \n`*") in ALLOWED_TOOL_NAMES or bool(_from_python_call(content))


def find_textual_calls(content: str | None, allowed: set[str] | frozenset[str]) -> list[TextualCall]:
    """Registered tool calls written as text in ``content`` (at most a few)."""
    if not content:
        return []
    if python_call := _from_python_call(content):
        return [c for c in python_call if c.name in allowed]
    if "<" not in content and "{" not in content:
        return []
    calls = _from_function_tags(content) + _from_invoke_tags(content) + _from_json(_TOOL_CALL_JSON_RE, content) + _from_json(_JSON_LINE_RE, content)
    calls += [TextualCall(name, args) for name, raw in _TOKEN_CALL_RE.findall(content) if isinstance(args := _coerce(raw), dict)]
    for call in calls:
        call.name = _ALIASES.get(call.name, call.name)
    return [c for c in calls if c.name in allowed][:MAX_TEXTUAL_CALLS]


def _is_json_tool_line(match: re.Match[str]) -> str:
    """Blank a JSON line that calls a registered tool; keep any other JSON. [IV]

    A bare JSON object can be a legitimate answer ("give me that as JSON"), so
    only lines naming one of our tools count as leaked calls.
    """
    from .registry import ALLOWED_TOOL_NAMES

    try:
        call = _call_from_json(json.loads(match.group(1)))
    except ValueError:
        return match.group(0)
    if call and _ALIASES.get(call.name, call.name) in ALLOWED_TOOL_NAMES:
        return ""
    return match.group(0)


@lru_cache(maxsize=1)
def _botched_call_re() -> re.Pattern[str]:
    """Markup only a botched call has: ``<|tool...``, or a tag named after a tool or parameter of ours.

    Only names with "_" count: an answer about HTML or XML may well hold <url> or <query>. [IV]
    """
    from .registry import get_registry

    functions = [schema["function"] for schema in get_registry().schemas()]
    names = {name for f in functions for name in (f["name"], *f["parameters"].get("properties", {})) if "_" in name}
    return re.compile(rf"<\|tool|</?(?:{'|'.join(sorted(names))})\b[^>]*>")


def strip_textual_calls(content: str | None) -> str:
    """``content`` with any written-out tool-call markup removed; "" when some of it cannot be read."""
    if not content or _is_bare_call(content):
        return ""
    text = _FUNCTION_RE.sub("", content)
    text = _INVOKE_RE.sub("", text)
    text = _TOOL_CALL_JSON_RE.sub("", text)
    text = _JSON_LINE_RE.sub(_is_json_tool_line, text)
    text = _STRAY_TAG_RE.sub("", text)
    if _botched_call_re().search(text):
        return ""  # "let me check <get_price> BTC": a promise nobody keeps is no answer
    if text != content:  # tidy only after taking something out, and never the start of a line: that is how code is indented [IV]
        text = re.sub(r"(?<=\S)[ \t]{2,}", " ", re.sub(r"\n{3,}", "\n\n", text))
    return text.strip()


def has_textual_call_markup(content: str | None) -> bool:
    if not content:
        return False
    if _is_bare_call(content) or any(pattern.search(content) for pattern in (_FUNCTION_RE, _INVOKE_RE, _TOOL_CALL_JSON_RE, _botched_call_re())):
        return True
    return any(_is_json_tool_line(m) == "" for m in _JSON_LINE_RE.finditer(content))
