"""Read small text attachments (e.g., .txt) from Discord messages."""

from __future__ import annotations

import codecs
import logging
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import discord

logger = logging.getLogger(__name__)


def _decode(data: bytes) -> str:
    """Decode text bytes. UTF-16 needs its byte-order mark: without that check, an
    accented Windows text file "succeeds" as UTF-16 and comes out as Chinese. [IV]
    """
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError as exc:
            logger.debug(f"decoding failed ({encoding}): {exc}")
    return data.decode("latin-1")


async def read_attachment_text(att: discord.Attachment, limit_bytes: int = 262_144) -> str | None:
    """Read and decode a text attachment, or None if it is empty, unreadable or too big.

    Line breaks and indentation stay: Discord turns a long paste into message.txt,
    and code, logs and lists mean nothing on one line.
    """
    try:
        data = await att.read()
        if not isinstance(data, (bytes, bytearray)) or len(data) > int(limit_bytes):
            return None
        text = _decode(bytes(data)).replace("\x00", "")
        text = "\n".join(line.rstrip() for line in text.splitlines())
        return re.sub(r"\n{3,}", "\n\n", text).strip() or None
    except (AttributeError, TypeError, ValueError):
        # Keep silent; caller decides on fallback/logging
        return None
