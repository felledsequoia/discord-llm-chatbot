"""The short names on an answer: `text`, `embed` and `file`."""

from io import BytesIO

from discord import Embed, File

from bot.action import BotAction


def test_text_is_the_content() -> None:
    action = BotAction(content="Hello")
    assert action.text == "Hello"
    action.text = "World"
    assert action.content == "World"


def test_embed_and_file_are_the_first_ones() -> None:
    embed, file = Embed(title="Test"), File(BytesIO(b"hello"), filename="test.txt")
    action = BotAction(embeds=[embed, Embed(title="Second")], files=[file])
    assert (action.embed.title, action.file) == ("Test", file)
    assert (BotAction().embed, BotAction().file) == (None, None)
