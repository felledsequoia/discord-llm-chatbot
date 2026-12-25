"""The parts of a long text that say most about a question. [PA][IV]

A page holds up to 60,000 characters and the answer a few hundred of them. Handing over
only those lets the model answer from the search itself, instead of opening page after page.
"""

from __future__ import annotations

import re
from collections import Counter
from math import log

PART_CHARS = 200
MAX_SENTENCE_CHARS = 400
GAP = " … "
SAID_BEFORE = 0.3  # what a word still counts for once it has been shown

_WORD_RE = re.compile(r"[^\W_]+(?:[.,]\d+)*")  # 3.15 and 1,049 are one word each
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")
_AMOUNT_RE = re.compile(r"[$£€¥]\s?\d|\d\s?(?:USD|GBP|EUR|CHF)\b")
_AMOUNT = "$"  # stands for any amount of money
_COMMON = frozenset(
    "a about an and are as at be been by can current did do does for from had has have how i in is it its last latest me month much "
    "new now of on or recent right so that the their there they this to today vs was week were what when where which who why will "
    "with year you".split()
)


def _words(text: str) -> set[str]:
    """The words of ``text``. A plural counts as its singular; an amount of money also counts as a price."""
    words = {word[:-1] if len(word) > 3 and word.endswith("s") else word for word in _WORD_RE.findall(text.lower())}
    return words | {"price", "cost", _AMOUNT} if _AMOUNT_RE.search(text) else words


def telling_words(text: str) -> set[str]:
    """The words of ``text`` that say what it is about; a question for a price wants an amount too."""
    words = _words(text) - _COMMON
    return words | {_AMOUNT} if words & {"price", "cost"} else words


def _parts(text: str) -> list[str]:
    """``text`` cut at sentence and line ends into parts of about PART_CHARS."""
    parts: list[str] = []
    for line in filter(None, map(str.strip, text.splitlines())):
        for number, sentence in enumerate(_SENTENCE_END_RE.split(line)):
            for start in range(0, len(sentence), MAX_SENTENCE_CHARS):
                piece = sentence[start : start + MAX_SENTENCE_CHARS]
                if parts and len(parts[-1]) + len(piece) < PART_CHARS:
                    parts[-1] += (" " if number else "\n") + piece
                else:
                    parts.append(piece)
    return parts


def best_passages(text: str, question: str, limit: int, known: str = "") -> str:
    """Up to ``limit`` characters of ``text``, in its own order: what matches ``question`` best.

    A word that few parts share tells more than one that is everywhere, and one that was
    already shown tells little. ``known`` is what the reader has seen of the text, such as its
    title. Without it the opening comes first, because that says what the text is.
    """
    parts = _parts(text)
    wanted = telling_words(question)
    matches = [wanted & _words(part) for part in parts]
    spread = Counter(word for found in matches for word in found)
    weight = {word: log(1 + len(parts) / count) for word, count in spread.items()}
    shown = _words(known)

    def worth(index: int) -> float:
        return sum(weight[word] * (SAID_BEFORE if word in shown else 1) for word in matches[index])

    chosen: list[int] = []
    left = {index for index, found in enumerate(matches) if found or (index == 0 and not known)}
    room = limit
    while left:
        best = 0 if not known and 0 in left else max(left, key=lambda index: (worth(index), -index))
        chosen.append(best)
        shown |= matches[best]
        room -= len(parts[best]) + len(GAP)
        left = {index for index in left - {best} if len(parts[index]) + len(GAP) <= room}

    passages = ""
    for index in sorted(chosen):
        joint = "\n" if index - 1 in chosen else GAP
        passages += (joint if passages else "") + parts[index]
    return passages
