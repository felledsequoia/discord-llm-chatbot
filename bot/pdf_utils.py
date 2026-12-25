"""Read PDFs: text with PyMuPDF, scanned pages with Tesseract."""

import os
import shutil
import subprocess  # nosec B404
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .time_budget import remaining_seconds
from .utils.logging import get_logger

logger = get_logger(__name__)

try:
    import fitz  # PyMuPDF

    PYMUPDF_AVAILABLE = True
except ImportError:
    fitz = None
    PYMUPDF_AVAILABLE = False
    logger.warning("PyMuPDF (fitz) is not installed. PDF processing is disabled.")

TESSERACT = shutil.which("tesseract")
if TESSERACT is None:
    logger.warning("Tesseract is not in PATH. Scanned PDFs cannot be read.")

# PyMuPDF does not support several threads at once: hold this for every call into it. [REH]
_READ_LOCK = threading.Lock()

# Scanned pages [CMV]
_SCAN_DPI = 300  # small print needs it: at 200 dpi up to 29% of the words were lost
_SCAN_MAX_SIDE_PX = 5000  # a poster at 300 dpi takes hundreds of MB [RM]
_SCAN_WORKERS = 2  # half of the NAS's cores; 3 or 4 gain little
_SCAN_BUDGET_S = 90.0  # what is read by then is used [REH]
_REPLY_RESERVE_S = 60.0  # left for writing the answer


def _tesseract_env() -> dict[str, str]:
    """One thread per page, since pages run side by side, and where the language files are.

    Entware's Tesseract looks for those in the current folder, so no scan could be read. [REH][PA]
    """
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    language_files = Path(TESSERACT or "").resolve().parent.parent / "share" / "tessdata"
    if TESSERACT and language_files.is_dir():
        env.setdefault("TESSDATA_PREFIX", str(language_files))
    return env


def read_pdf_text(data: bytes, max_chars: int) -> str:
    """Text of a PDF held in memory, up to *max_chars*. "" for a scan or a damaged or locked file."""
    if not PYMUPDF_AVAILABLE:
        return ""
    parts: list[str] = []
    try:
        with _READ_LOCK, fitz.open(stream=data, filetype="pdf") as doc:
            for page in doc:
                parts.append(page.get_text())
                if sum(map(len, parts)) >= max_chars:
                    break
    except (RuntimeError, ValueError) as exc:
        logger.info("pdf.unreadable error=%s", exc)
    return "".join(parts)[:max_chars].strip()


def _scanned_pages(doc: "fitz.Document", texts: list[str]) -> list[int]:
    """Pages that are only a picture of text: all of them when the file has next to no text,
    else the empty ones when they are at least half (a scan behind a typed cover page).
    """
    if sum(len(text.strip()) for text in texts) < 100:
        return list(range(len(texts)))
    empty = [n for n, text in enumerate(texts) if len(text.strip()) < 20 and doc[n].get_images()]
    return empty if 2 * len(empty) >= len(texts) else []


def _read_scan(doc: "fitz.Document", number: int, env: dict[str, str], deadline: float) -> str | None:
    """Text on one scanned page, or None when the time is up."""
    if time.monotonic() >= deadline:
        return None
    with _READ_LOCK:
        page = doc.load_page(number)
        dpi = min(_SCAN_DPI, int(72 * _SCAN_MAX_SIDE_PX / max(page.rect.width, page.rect.height)))
        image = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY).tobytes("pnm")
    left = max(1.0, deadline - time.monotonic())
    try:
        done = subprocess.run(  # nosec B603
            [TESSERACT, "stdin", "stdout", "--dpi", str(dpi)], input=image, capture_output=True, timeout=left, env=env, check=False
        )
    except subprocess.TimeoutExpired:
        return None
    if done.returncode != 0:
        raise RuntimeError(f"Tesseract failed: {done.stderr.decode(errors='replace').strip()[:200]}")
    return done.stdout.decode("utf-8", errors="replace")


def _read_scans(doc: "fitz.Document", numbers: list[int]) -> dict[int, str]:
    """Text of the scanned pages, first page first, as many as the time allows."""
    left = remaining_seconds()
    budget = _SCAN_BUDGET_S if left is None else min(_SCAN_BUDGET_S, left - _REPLY_RESERVE_S)
    deadline = time.monotonic() + budget
    env = _tesseract_env()
    pool = ThreadPoolExecutor(_SCAN_WORKERS, thread_name_prefix="scan")
    try:
        found = pool.map(lambda number: _read_scan(doc, number, env, deadline), numbers)
        return {number: text for number, text in zip(numbers, found, strict=True) if text is not None}
    finally:
        pool.shutdown(cancel_futures=True)


def _join_pages(texts: list[str], unread: int) -> str:
    """All page texts, with page numbers when there are several, and how many scans are missing."""
    if len(texts) == 1:
        return texts[0].strip()
    parts = [f"[Page {number}]\n{text.strip()}" for number, text in enumerate(texts, start=1) if text.strip()]
    if parts and unread:
        parts.append(f"[{unread} of the {len(texts)} pages are scans there was no time to read.]")
    return "\n\n".join(parts)


class PDFProcessor:
    """Text and metadata of a PDF file."""

    def __init__(self) -> None:
        self.supported = PYMUPDF_AVAILABLE

    def extract_all(self, file_path: str | Path) -> dict[str, Any]:
        """Read a PDF. "error" says why there is no text."""
        result: dict[str, Any] = {"text": "", "metadata": {}, "is_scanned": False, "page_count": 0, "extraction_method": "none", "error": None}
        if not self.supported:
            return result | {"error": "PyMuPDF (fitz) is not installed."}
        try:
            with open(file_path, "rb") as file:
                if b"%PDF" not in file.read(1024):
                    return result | {"error": "Not a valid PDF file"}
            with _READ_LOCK:
                doc = fitz.open(file_path, filetype="pdf")
            try:
                self._read(doc, result)
            finally:
                with _READ_LOCK:
                    doc.close()
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning(f"pdf.failed error={exc}")
            result["error"] = str(exc)
        return result

    def _read(self, doc: "fitz.Document", result: dict[str, Any]) -> None:
        with _READ_LOCK:
            if doc.needs_pass:
                result["error"] = "The PDF is locked with a password"
                return
            texts = [page.get_text() for page in doc]
            result.update(metadata={**(doc.metadata or {}), "page_count": len(texts)}, page_count=len(texts), extraction_method="pymupdf")
            scans = _scanned_pages(doc, texts)
        unread = len(scans)
        if scans and TESSERACT is None:
            result["error"] = "Scanned PDF, and Tesseract (text recognition) is not installed"
        elif scans:
            result.update(is_scanned=True, extraction_method="ocr")
            try:
                found = _read_scans(doc, scans)
                unread -= len(found)
                for number, text in found.items():
                    texts[number] = max(texts[number], text, key=lambda t: len(t.strip()))
            except (OSError, RuntimeError) as exc:
                logger.warning(f"pdf.scan_failed error={exc}")
                result["error"] = str(exc)
        result["text"] = _join_pages(texts, unread)
        if result["text"]:
            result["error"] = None
        elif not result["error"]:
            result["error"] = "There was no time to read this scan" if unread else "Could not extract text from PDF"
