"""The owner's settings for the model count on every way to an answer, not only on the one without tools."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot.tools import inference
from bot.tools import ToolContext, inference
from tests.test_tool_textual_calls import CFG, _install, _response

OWNER = {**CFG, "TOOLS_MAX_ITERATIONS": 1, "TEMPERATURE": 0.3, "PRESENCE_PENALTY": 0.4, "MAX_RESPONSE_TOKENS": 77}
SENT = {"temperature": 0.3, "presence_penalty": 0.4, "max_tokens": 77}


def _settings_of(request: dict) -> dict:
    return {name: request.get(name) for name in SENT}


async def test_with_tools_and_when_told_to_conclude(monkeypatch) -> None:
    lookup = SimpleNamespace(id="1", function=SimpleNamespace(name="web_search", arguments='{"query": "q"}'))
    monkeypatch.setattr(inference, "execute_tool", AsyncMock(return_value=SimpleNamespace(to_message_content=lambda: "stats")))
    model = _install(monkeypatch, [_response(tool_calls=[lookup]), _response("the answer")])

    assert await inference.run_tool_conversation(prompt="q", ctx=ToolContext(), cfg=OWNER) == "the answer"

    assert ["tools" in request for request in model.calls] == [True, False]
    assert [_settings_of(request) for request in model.calls] == [SENT, SENT]


async def test_from_results_the_bot_already_has(monkeypatch) -> None:
    model = _install(monkeypatch, [_response("the answer")])
    assert await inference.answer_from_context(prompt="q", context="results", cfg=OWNER) == "the answer"
    assert [_settings_of(request) for request in model.calls] == [SENT]
