"""EvidenceBundle must not quietly drop most of a long post or transcript. [REH]"""

from __future__ import annotations

from bot.evidence import CUT_MARKER, MAX_SOURCE_CHARS, EvidenceBundle


def test_long_post_reaches_the_model_whole() -> None:
    post = "word " * 2000 + "THE CONCLUSION"  # 10,014 chars; live posts of 10,091 were cut at 2,000
    assert "THE CONCLUSION" in EvidenceBundle(caption_text=post).compose()


def test_long_transcript_keeps_its_instructions() -> None:
    bundle = EvidenceBundle(extra_sections={"Audio Transcript": "talk " * 2300, "STT Instructions": "use the transcript"})
    composed = bundle.compose()
    assert "use the transcript" in composed
    assert CUT_MARKER not in composed


def test_a_cut_is_marked() -> None:
    composed = EvidenceBundle(caption_text="x" * (MAX_SOURCE_CHARS + 1)).compose()
    assert composed.endswith(CUT_MARKER)
