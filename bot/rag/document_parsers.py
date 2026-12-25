"""Document parsing for chat and RAG: TXT, MD, HTML, PDF, DOCX, EPUB and MOBI files."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import resource
import signal
import sys
from asyncio.subprocess import DEVNULL, PIPE
from collections.abc import Callable, Iterator
from contextlib import suppress
from itertools import groupby
from pathlib import Path
from typing import Any

from bot.time_budget import remaining_seconds, set_deadline
from bot.utils.attachment_text import decode_text

logger = logging.getLogger(__name__)

_MOBI_MIN_RUN = 20  # shorter runs of readable bytes are chance

# Reading in a process of its own, see read_apart [CMV]
_READ_APART = {".pdf", ".docx", ".epub", ".html", ".htm"}
_MAX_MEMORY_BYTES = 1536 * 1024 * 1024
_MAX_READ_S = 100.0  # scans get 90 of them
_MAX_CHARS = 10_000_000  # War and Peace, three times
_ENV_PASSED_ON = ("PATH", "LD_LIBRARY_PATH", "TESSDATA_PREFIX", "HOME", "LANG", "TMPDIR")  # and no keys [SFT]
_SLOTS = asyncio.Semaphore(2)
_PROJECT = Path(__file__).resolve().parents[2]


def _visible_text(markup: str | bytes) -> tuple[str, str]:
    """Title and visible text of an HTML page, one line per text line."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(markup, "html.parser")
    title = soup.title.get_text().strip() if soup.title else ""
    for tag in soup(["script", "style"]):
        tag.decompose()
    lines = (line.strip() for line in soup.get_text().splitlines())
    return title, "\n".join(line for line in lines if line)


def _read_text(file_path: Path) -> tuple[str, dict[str, Any]]:
    return decode_text(file_path.read_bytes()), {"parser_type": "text"}


def _read_markdown(file_path: Path) -> tuple[str, dict[str, Any]]:
    content = decode_text(file_path.read_bytes())
    headers = re.findall(r"^#+\s+(.+)$", content, re.MULTILINE)
    metadata: dict[str, Any] = {"parser_type": "markdown", "header_count": len(headers)}
    if headers:
        metadata["first_header"] = headers[0]
    return content, metadata


def _read_html(file_path: Path) -> tuple[str, dict[str, Any]]:
    title, content = _visible_text(decode_text(file_path.read_bytes()))
    return content, {"parser_type": "html", "html_title": title}


def _read_pdf(file_path: Path) -> tuple[str, dict[str, Any]]:
    from bot.pdf_utils import PDFProcessor  # only ever needed in the process apart [RM]

    result = PDFProcessor().extract_all(file_path)
    if result["error"]:
        raise ValueError(result["error"])
    return result["text"], {"parser_type": "pdf", "page_count": result["page_count"], "extraction_method": result["extraction_method"]}


def _docx_lines(document: Any) -> Iterator[str]:
    """Paragraphs and table rows, in the order they stand on the page."""
    for block in document.iter_inner_content():
        if hasattr(block, "rows"):
            for row in block.rows:
                # A merged cell is listed once for every column it covers.
                cells = [" ".join(next(same).text.split()) for _, same in groupby(row.cells, key=lambda cell: cell._tc)]
                yield " | ".join(cells)
        else:
            yield block.text


def _read_docx(file_path: Path) -> tuple[str, dict[str, Any]]:
    from docx import Document

    lines = [line for line in _docx_lines(Document(str(file_path))) if line.strip(" |")]
    return "\n".join(lines), {"parser_type": "docx", "paragraph_count": len(lines)}


def _read_epub(file_path: Path) -> tuple[str, dict[str, Any]]:
    import ebooklib
    from ebooklib import epub

    book = epub.read_epub(str(file_path))
    # The spine is the reading order; the file list has no order.
    in_order = [book.get_item_with_id(entry[0]) for entry in book.spine]
    chapters = []
    for item in in_order or book.get_items_of_type(ebooklib.ITEM_DOCUMENT):
        text = _visible_text(item.get_content())[1] if item is not None else ""
        if text:
            chapters.append(f"[Chapter {len(chapters) + 1}]\n{text}")
    metadata: dict[str, Any] = {"parser_type": "epub", "chapter_count": len(chapters)}
    for key, name in (("book_title", "title"), ("book_author", "creator")):
        found = book.get_metadata("DC", name)
        if found:
            metadata[key] = found[0][0]
    return "\n\n".join(chapters), metadata


def _read_mobi(file_path: Path) -> tuple[str, dict[str, Any]]:
    """Readable bytes of a MOBI file. Only good for uncompressed books."""
    runs = (chunk.decode("utf-8", errors="ignore") for chunk in file_path.read_bytes().split(b"\x00"))
    text = " ".join(run for run in runs if len(run) > _MOBI_MIN_RUN and run.isprintable())
    return re.sub(r"\s+", " ", text), {"parser_type": "mobi", "extraction_method": "basic_binary"}


_READERS: dict[str, Callable[[Path], tuple[str, dict[str, Any]]]] = {
    ".txt": _read_text,
    ".md": _read_markdown,
    ".markdown": _read_markdown,
    ".html": _read_html,
    ".htm": _read_html,
    ".pdf": _read_pdf,
    ".docx": _read_docx,
    ".epub": _read_epub,
    ".mobi": _read_mobi,
}


async def read_apart(file_path: Path, extension: str, seconds: float | None = None) -> tuple[str, dict[str, Any]]:
    """Text and metadata of a document, read in a process of its own.

    A Word file of 0.6 MB can take 3 GB and two minutes, a damaged file can crash its parser, and
    MuPDF stops the whole bot while it draws a page. There, none of that reaches the bot, and a
    reply that is called off takes its reader along. [RM][REH][PA]

    *seconds* is the time there is, by default what is left for the reply. Scans need over a minute.

    Raises:
        ValueError: why there is no text
    """
    async with _SLOTS:
        left = remaining_seconds() if seconds is None else seconds
        limit = _MAX_READ_S if left is None else min(_MAX_READ_S, max(1.0, left))
        code, answer, complaints = await _run_reader(limit, extension, str(file_path.resolve()), "" if left is None else str(left))
    if code:
        logger.warning("doc.reader_died kind=%s code=%s error=%s", extension, code, complaints.decode(errors="replace").strip()[-300:])
        raise ValueError("This file is damaged, or too big once unpacked")
    result = json.loads(answer)
    if "error" in result:
        raise ValueError(result["error"])
    return result["text"], result["metadata"]


async def _run_reader(limit: float, *arguments: str) -> tuple[int | None, bytes, bytes]:
    """Exit code, answer and complaints of _main, run in a new process for at most *limit* seconds."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "bot.rag.document_parsers", *arguments,
        stdin=DEVNULL, stdout=PIPE, stderr=PIPE, cwd=_PROJECT, start_new_session=True,
        env={name: os.environ[name] for name in _ENV_PASSED_ON if name in os.environ},
    )  # fmt: skip
    try:
        answer, complaints = await asyncio.wait_for(process.communicate(), limit)
    except TimeoutError:
        raise ValueError("Reading this file takes too long") from None
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)  # Tesseract too
            await process.wait()
    return process.returncode, answer, complaints


def _main() -> None:
    """The other end of read_apart: read one document, print it as JSON."""
    extension, file_path, left = sys.argv[1:]
    answer = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)  # MuPDF prints its complaints to stdout
    resource.setrlimit(resource.RLIMIT_AS, (_MAX_MEMORY_BYTES, _MAX_MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (int(_MAX_READ_S), int(_MAX_READ_S)))  # should the bot be gone
    if left:
        set_deadline(float(left))
    try:
        text, metadata = _READERS[extension](Path(file_path))
        result: dict[str, Any] = {"text": text[:_MAX_CHARS], "metadata": metadata}
    except ValueError as exc:  # any other error ends the process, and read_apart logs it
        result = {"error": str(exc).replace(file_path, "the file")}
    with answer:
        json.dump(result, answer)


class DocumentParserFactory:
    """Reads a document with the parser for its type."""

    def get_supported_extensions(self) -> set[str]:
        """Get set of supported file extensions."""
        return set(_READERS)

    def get_parser(self, file_path: str | Path) -> str | None:
        """Get parser type for given file path."""
        extension = Path(file_path).suffix.lower()
        return extension[1:] if extension in _READERS else None

    async def parse_document(self, file_path: str | Path, extension: str | None = None) -> tuple[str, dict[str, Any]]:
        """Return a document's text and metadata. *extension* overrides the one in the name.

        Off the event loop: a big e-book takes seconds, and the whole bot would wait. [PA]

        Raises:
            ValueError: the type is not supported, or the file has no readable text
            FileNotFoundError: the file does not exist
        """
        file_path = Path(file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")
        extension = extension if extension is not None else file_path.suffix.lower()
        reader = _READERS.get(extension)
        if reader is None:
            raise ValueError(f"Unsupported file type: {extension or 'unknown'}")
        if extension in _READ_APART:
            content, metadata = await read_apart(file_path, extension)
        else:
            content, metadata = await asyncio.to_thread(reader, file_path)
        content = content.strip()
        common = {
            "file_type": extension.removeprefix("."),
            "char_count": len(content),
            "line_count": len(content.splitlines()),
            "file_size": file_path.stat().st_size,
        }
        return content, common | metadata


# Global factory instance
document_parser_factory = DocumentParserFactory()


# Utility functions for backward compatibility
def get_supported_extensions() -> set[str]:
    """Get supported file extensions."""
    return document_parser_factory.get_supported_extensions()


def get_parser(file_path: str | Path) -> str | None:
    """Get parser type for file."""
    return document_parser_factory.get_parser(file_path)


async def parse_document(file_path: str | Path) -> tuple[str, dict]:
    """Parse document and return content and metadata."""
    return await document_parser_factory.parse_document(file_path)


if __name__ == "__main__":
    _main()
