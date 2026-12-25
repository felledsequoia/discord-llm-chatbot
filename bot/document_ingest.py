"""Text of attached and linked documents: PDF (scans too), Word, e-books, web pages, plain text."""

from __future__ import annotations

import asyncio
import tempfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .rag.document_parsers import document_parser_factory
from .utils.logging import get_logger

if TYPE_CHECKING:
    import discord

logger = get_logger(__name__)

MAX_PROMPT_CHARS = 200_000
MAX_UNPACKED_BYTES = 200 * 1024 * 1024  # a small Word file or e-book can unpack to gigabytes [RM]


def fit_prompt(text: str) -> str:
    """The start of a very long document, with a note that says so. [REH]"""
    if len(text) <= MAX_PROMPT_CHARS:
        return text
    percent = 100 * MAX_PROMPT_CHARS // len(text)
    return f"{text[:MAX_PROMPT_CHARS]}\n\n[Only the first {percent}% of this document fits here. Say so if the answer may be in the rest.]"


def _kind_of(path: Path, extension: str) -> str:
    """The document type, from the content: names say nothing (arxiv.org/pdf/1706.03762) or lie. [IV]"""
    with path.open("rb") as file:
        head = file.read(8192)
    if not head:
        raise ValueError("The file is empty")
    if b"%PDF" in head[:1024]:
        return ".pdf"
    if head.startswith(b"PK\x03\x04"):
        with zipfile.ZipFile(path) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > MAX_UNPACKED_BYTES:
                raise ValueError("Unpacked, this file is too big to read")
            names = set(archive.namelist())
        if "word/document.xml" in names:
            return ".docx"
        if "META-INF/container.xml" in names:
            return ".epub"
    elif extension not in document_parser_factory.get_supported_extensions() and b"\x00" not in head:
        return ".txt"  # code, CSV, a log
    return extension


async def _ingest(path: Path, extension: str, source: dict[str, str]) -> dict[str, Any]:
    """Read a saved document, log how it went, and remove the file. Never raises. [REH][RM]"""
    result: dict[str, Any] = {"text": "", "metadata": {}, "error": None}
    kind = extension
    try:
        kind = await asyncio.to_thread(_kind_of, path, extension)
        result["text"], result["metadata"] = await document_parser_factory.parse_document(path, kind)
        if not result["text"]:
            result["error"] = "No text found in the document"
    except Exception as exc:  # noqa: BLE001 - a broken file can fail in any parser
        result["error"] = str(exc) or type(exc).__name__
    finally:
        path.unlink(missing_ok=True)
    detail = {"kind": kind, "chars": len(result["text"]), "pages": result["metadata"].get("page_count", "-"), "error": result["error"], **source}
    if result["error"]:
        logger.warning("doc.parse.failed", extra={"subsys": "doc", "event": "doc.parse.failed", "detail": detail})
    else:
        logger.info("doc.parse.success", extra={"subsys": "doc", "event": "doc.parse.success", "detail": detail})
    return result


async def ingest_document_attachment(attachment: discord.Attachment) -> dict[str, Any]:
    """Text of an attached document, as {"text", "metadata", "error"}."""
    filename = getattr(attachment, "filename", None) or "unknown"
    extension = Path(filename).suffix.lower()
    with tempfile.NamedTemporaryFile(delete=False, suffix=extension) as file:
        path = Path(file.name)
    try:
        await attachment.save(path)
    except Exception as exc:  # noqa: BLE001
        path.unlink(missing_ok=True)
        logger.warning(f"doc.download_failed name={filename[:100]} error={exc}")
        return {"text": "", "metadata": {}, "error": f"Discord did not hand over the file: {exc}"}
    return await _ingest(path, extension, {"filename": filename[:100]})


async def ingest_document_from_url(url: str) -> dict[str, Any]:
    """Text of a linked document, as {"text", "metadata", "error"}."""
    from .url_classifier import _extract_filename_from_url, download_url_to_temp

    extension = Path(_extract_filename_from_url(url) or "document").suffix.lower()
    path, error = await download_url_to_temp(url, suffix=extension)
    if path is None:
        logger.warning(f"doc.download_failed url={url[:200]} error={error}")
        return {"text": "", "metadata": {"source_url": url}, "error": f"Failed to download document: {error}"}
    result = await _ingest(path, extension, {"url": url[:200]})
    result["metadata"]["source_url"] = url
    return result
