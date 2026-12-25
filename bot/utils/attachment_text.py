"""Read text attachments (.txt, code, logs) from Discord messages."""

from __future__ import annotations

import asyncio
import codecs
import logging
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import discord

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 20 * 1024 * 1024  # read into memory whole [RM]


def decode_text(data: bytes) -> str:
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


def _clean_text(data: bytes) -> str:
    """Line breaks and indentation stay: Discord turns a long paste into message.txt,
    and code, logs and lists mean nothing on one line.
    """
    text = decode_text(data).replace("\x00", "")
    text = "\n".join(line.rstrip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


async def read_attachment_text(att: discord.Attachment) -> str | None:
    """Read and decode a text attachment, or None if it is empty, too big or cannot be fetched."""
    try:
        if (getattr(att, "size", None) or 0) > MAX_FILE_BYTES:
            return None
        data = await att.read()
        return await asyncio.to_thread(_clean_text, bytes(data)) or None
    except Exception as exc:  # noqa: BLE001 - the reply goes on without the file
        logger.warning(f"attachment.unreadable name={getattr(att, 'filename', '?')} error={exc}")
        return None
