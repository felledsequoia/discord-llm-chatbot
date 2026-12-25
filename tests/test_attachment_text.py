"""Reading .txt uploads, including the message.txt Discord makes out of a long paste."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.utils.attachment_text import MAX_FILE_BYTES, read_attachment_text


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"def f():\r\n    return 1  \r\n\r\n\r\n\r\nprint(f())\r\n", "def f():\n    return 1\n\nprint(f())"),
        ("caf\u00e9".encode("cp1252"), "caf\u00e9"),  # even number of bytes: used to come out as Chinese
        ("h\u00e9llo".encode("utf-16"), "h\u00e9llo"),
        ("\ufeffhi".encode(), "hi"),
        (b"  \n ", None),
    ],
)
async def test_text_uploads_keep_their_lines_and_letters(data, expected) -> None:
    upload = SimpleNamespace(size=len(data), read=AsyncMock(return_value=data))
    assert await read_attachment_text(upload) == expected


async def test_a_huge_file_is_not_even_downloaded() -> None:
    upload = SimpleNamespace(size=MAX_FILE_BYTES + 1, read=AsyncMock(return_value=b"x"))
    assert await read_attachment_text(upload) is None
    upload.read.assert_not_awaited()
