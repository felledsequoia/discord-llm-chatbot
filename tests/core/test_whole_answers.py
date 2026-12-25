"""What the model wrote is what people get. A clean-up made for picture notes cut every answer at 1000 characters."""

import re

import pytest

from tests.live_bot import AT_BOT, MEMBER

ANSWERS = {
    "longer than one message": " ".join(f"part {i} of the story: the cat sat on the mat and looked out of the window for a while." for i in range(40)),
    "a list about rules": "how chess openings work:\n- the first rule is to control the centre\n- get your knights out early\n- a good rule: castle before move ten\n1. one more rule, about pawns\n2. follow the guidelines of your club",
    "words that looked like thinking": "let me break down the plot, i need to follow it myself. " + "the detective finds a letter in the garden and reads it twice. " * 25,
}

CODE = "```python\nNAMES = [\n    'a',\n]\n\ndef Load(path):\n    if path:\n        return open(path).read()\n    return ''\n```"

CODE_ANSWERS = {
    "in a sentence": f"here you go:\n{CODE}\ncall it with a path.",
    "alone": CODE,
    "cut by the token limit": f"here you go:\n{CODE.removesuffix(chr(10) + '```')}",
}


@pytest.fixture(params=[True, False], ids=["with tools", "without tools"])
def ask(request, live_bot, monkeypatch):
    """Ask the real bot something, with the model's answer decided beforehand."""
    monkeypatch.setitem(live_bot.bot.router.config, "TOOLS_ENABLED", request.param)

    async def _ask(answer: str) -> str:
        monkeypatch.setattr("tests.live_bot.MODEL_ANSWER", answer)
        return await live_bot.type(f"{AT_BOT} tell me", by=MEMBER)

    return _ask


def _letters(text: str) -> str:
    """The text without what the persona changes: capitals and line breaks."""
    return re.sub(r"\s", "", text).lower()


@pytest.mark.parametrize("answer", ANSWERS.values(), ids=ANSWERS)
async def test_an_answer_arrives_whole(ask, answer: str) -> None:
    assert _letters(await ask(answer)) == _letters(answer)


@pytest.mark.parametrize("answer", CODE_ANSWERS.values(), ids=CODE_ANSWERS)
async def test_code_arrives_as_it_was_written(ask, answer: str) -> None:
    assert CODE in await ask(answer)


async def test_code_longer_than_one_message_keeps_every_line(ask, live_bot) -> None:
    lines = [f"        step_{i} = compute({i}, scale=0.{i}, name='the {i}th step of the way')" for i in range(60)]
    await ask("```python\ndef run():\n    if ready:\n" + "\n".join(lines) + "\n```")
    parts = live_bot.sent
    assert len(parts) > 1
    assert all(part.count("```") == 2 for part in parts)
    assert [line for part in parts for line in part.split("\n") if "step_" in line] == lines


async def test_the_owner_can_set_the_longest_reply(ask, monkeypatch) -> None:
    monkeypatch.setenv("TEXT_FINAL_MAX_CHARS", "400")
    sent = await ask(ANSWERS["longer than one message"])
    assert 300 < len(sent) <= 401
    assert sent.endswith("for a while.…")
