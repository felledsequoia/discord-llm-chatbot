"""Reply instructions placed after fetched content so the bot adds to it instead of recapping it."""

from __future__ import annotations

import re

# Whole-message asks for an opinion. They want what a bare link wants: a take, not a recap.
_OPINION_ASK_RE = re.compile(
    r"(?:(?:any|your|ur)\s+)?(?:thoughts?|opinions?|takes?)(?:\s+on\s+(?:this|that|it))?"
    r"|wdyt|(?:what|wat)\s+(?:do|d'?)?\s*(?:you|u|ya)\s+think(?:\s+(?:of|about)\s+(?:this|that|it))?"
    r"|what(?:'?s|\s+is)\s+(?:your|ur)\s+(?:take|opinion)(?:\s+on\s+(?:this|that|it))?",
    re.IGNORECASE,
)

# Kept next to the content on purpose: the same rule in the long persona prompt alone was
# ignored by the text models, which kept paraphrasing the post back to the user. [CMV]
REPLY_NOTE_NO_USER_TEXT = (
    "### Reply note (internal, never mention it)\n\n"
    "The user has already seen this content. Do not summarise, paraphrase or quote it, and do not repeat its figures. "
    "Reply with one point of your own that is not in it: missing context or history, a flaw in the argument, who benefits, "
    "what happens next, a comparison, or a joke. Only state facts you are sure of; otherwise give a judgement. 1-3 sentences."
)

REPLY_NOTE_WITH_USER_TEXT = (
    "### Reply note (internal, never mention it)\n\n"
    "Answer the user's message. They have already seen the content: only recap it if they ask for a summary, explanation or "
    "translation, or ask what it says. If they just want your thoughts, give a point of your own that is not in it."
)


def reply_note_for(user_text: str | None) -> str:
    """Return the reply note that fits what the user wrote: a bare link or opinion ask, or a real question."""
    text = re.sub(r"<@!?\d+>", "", user_text or "").strip(" \t\r\n?!.,")
    if not text or _OPINION_ASK_RE.fullmatch(text):
        return REPLY_NOTE_NO_USER_TEXT
    return REPLY_NOTE_WITH_USER_TEXT


def with_reply_note(content: str, user_text: str | None, *, include_user_text: bool = False) -> str:
    """Append the user's own words (optionally) and the matching reply note to fetched content."""
    parts = [content.strip()]
    text = (user_text or "").strip()
    if include_user_text and text:
        parts.append(f"### Original Message Text:\n\n{text}")
    parts.append(reply_note_for(text))
    return "\n\n".join(parts)
