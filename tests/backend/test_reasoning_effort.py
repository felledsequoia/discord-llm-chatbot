"""REASONING_EFFORT (all providers) + NIM_THINKING (NIM override). [IV][REH]"""

from __future__ import annotations

import pytest

from bot.openai_backend import _nim_reasoning_extra_body, _reasoning_exclude_extra_body

OFF = {"chat_template_kwargs": {"enable_thinking": False}}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in ("REASONING_EFFORT", "NIM_THINKING", "NIM_VL_THINKING"):
        monkeypatch.delenv(key, raising=False)


def _on(effort: str) -> dict:
    return {"chat_template_kwargs": {"enable_thinking": True}, "reasoning_effort": effort}


@pytest.mark.parametrize(
    ("cfg", "expected"),
    [
        ({}, OFF),  # default: thinking off
        ({"REASONING_EFFORT": "none"}, OFF),
        ({"REASONING_EFFORT": "low"}, _on("low")),
        ({"REASONING_EFFORT": "medium"}, _on("medium")),
        ({"REASONING_EFFORT": "minimal"}, _on("low")),  # clamped for NIM
        ({"REASONING_EFFORT": "max"}, _on("high")),  # clamped for NIM
        ({"REASONING_EFFORT": "HIGH"}, _on("high")),
        ({"REASONING_EFFORT": "bogus"}, OFF),  # invalid -> ignored
        ({"NIM_THINKING": "1"}, {}),  # on, model default effort
        ({"NIM_THINKING": "1", "REASONING_EFFORT": "low"}, _on("low")),
        ({"NIM_THINKING": "0", "REASONING_EFFORT": "high"}, OFF),  # NIM_THINKING wins
        ({"NIM_VL_THINKING": "true"}, {}),  # legacy alias
    ],
)
def test_nim_reasoning_body(cfg, expected):
    assert _nim_reasoning_extra_body("nvidia", cfg) == expected


def test_nim_body_reads_process_env(monkeypatch):
    monkeypatch.setenv("REASONING_EFFORT", "low")
    assert _nim_reasoning_extra_body("nvidia", {}) == _on("low")


def test_nim_body_only_for_nvidia():
    assert _nim_reasoning_extra_body("openrouter", {"REASONING_EFFORT": "high"}) == {}


@pytest.mark.parametrize(
    ("cfg", "expected"),
    [
        ({}, {}),
        ({"REASONING_EFFORT": "xhigh"}, {"reasoning": {"effort": "xhigh"}}),
        ({"REASONING_EFFORT": "none"}, {"reasoning": {"effort": "none"}}),
        ({"OPENROUTER_REASONING_EXCLUDE": True}, {"reasoning": {"exclude": True}}),
        ({"OPENROUTER_REASONING_EXCLUDE": True, "REASONING_EFFORT": "low"}, {"reasoning": {"exclude": True, "effort": "low"}}),
        ({"NIM_THINKING": "0", "REASONING_EFFORT": "low"}, {"reasoning": {"effort": "low"}}),  # NIM_THINKING is NIM-only
    ],
)
def test_openrouter_reasoning_body(cfg, expected):
    assert _reasoning_exclude_extra_body("https://openrouter.ai/api/v1", cfg) == expected


def test_config_loads_both_keys():
    from bot.config._base import _build_config

    env = {"REASONING_EFFORT": "medium  # comment", "NIM_THINKING": "1"}
    cfg = _build_config(lambda key, default=None: env.get(key, default))
    assert cfg["REASONING_EFFORT"] == "medium"
    assert cfg["NIM_THINKING"] == "1"
