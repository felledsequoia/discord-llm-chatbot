"""Replies to image messages are not capped by default (TEXT_FINAL_MAX_CHARS) [REH]."""

from __future__ import annotations


from bot.router import Router

# Live NIM reply (2026-12-13) that was cut to 288 chars + "…" by the old 420 default.
LONG_REPLY = (
    "this chart is clean — shows exactly how everyone's eating off each other's plates. google drops gshard moe '21, "
    "deepseek refines it into sparse attention and mla, nvidia prunes and distills into minitron, meta interleaves "
    "rope/nope on llama 4, qwen stacks gated deltanet with n-gram ple. the real tell is how fast each lab copies the "
    "last one's trick inside a single release cycle, which is why the arrows all bunch up in 2025 and nobody owns an "
    "idea for longer than a quarter anymore."
)


def test_default_config_has_no_image_reply_cap(monkeypatch):
    from bot.config import load_config

    monkeypatch.delenv("TEXT_FINAL_MAX_CHARS", raising=False)
    assert load_config()["TEXT_FINAL_MAX_CHARS"] == 0


def test_zero_cap_keeps_full_reply():
    router = Router.__new__(Router)
    assert len(LONG_REPLY) > 420
    assert router._truncate_final_text(LONG_REPLY, 0) == LONG_REPLY


def test_explicit_cap_still_truncates_at_sentence():
    out = Router.__new__(Router)._truncate_final_text(LONG_REPLY, 420)
    assert out.endswith("ple.…")


def test_tweet_image_notes_use_notes_budget_not_reply_cap():
    router = Router.__new__(Router)
    router.config = {"VL_NOTES_MAX_CHARS": 1600, "VL_STRIP_REASONING": True}
    raw = "\n".join(f"line {i}: " + "word " * 15 for i in range(12))  # ~1000 chars, 12 lines
    notes = router._sanitize_perception_notes(raw)
    assert len(notes) > 420
    assert "line 11:" in notes
