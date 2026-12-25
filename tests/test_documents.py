"""Files people attach or link: what the bot takes them for, and what it reads from them."""

from __future__ import annotations

import asyncio
import io
import resource
import shutil
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import psutil
import pymupdf
import pytest
from docx import Document
from ebooklib import epub

from bot import document_ingest, pdf_utils
from bot.action import BotAction
from bot.attachment_classifier import AttachmentBucket, attachment_bucket
from bot.modality import InputItem, InputModality, map_item_to_modality
from bot.rag import document_parsers
from bot.router import Router

WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def upload(name: str, data: bytes = b"x", content_type: str | None = None, **extra) -> discord.Attachment:
    """A real discord.Attachment, as the library builds it from Discord's data."""
    http = SimpleNamespace(get_from_cdn=AsyncMock(return_value=data))
    url = f"https://cdn.discordapp.com/attachments/1/2/{name}"
    fields = {"id": 1, "filename": name, "size": len(data), "url": url, "proxy_url": url, **extra}
    return discord.Attachment(data=fields | ({"content_type": content_type} if content_type else {}), state=SimpleNamespace(http=http))


@pytest.fixture
def router(monkeypatch) -> Router:
    bot = SimpleNamespace(config={"VISION_ENABLED": False}, tts_manager=None, user=SimpleNamespace(id=1), loop=None, vision_orchestrator=None)
    return Router(bot)


async def read(router: Router, attachment: discord.Attachment) -> str:
    """What the model gets to see for one attachment."""
    item = InputItem("attachment", attachment, 0)
    return await router._handle_item_with_provider(item, await map_item_to_modality(item), None, message=MagicMock())


def word_file() -> bytes:
    document = Document()
    document.add_paragraph("Ferry times")
    table = document.add_table(2, 3)
    for cell, text in zip((c for row in table.rows for c in row.cells), ("Pier", "Leaves", "Price", "four", "nine", "12"), strict=True):
        cell.text = text
    table.cell(1, 1).merge(table.cell(1, 2))
    document.add_paragraph("Bring a coat.")
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def book(path) -> bytes:
    """An e-book whose files are listed last chapter first."""
    made = epub.EpubBook()
    made.set_title("Harbour")
    chapters = [epub.EpubHtml(title=name, file_name=f"{name}.xhtml", uid=name) for name in ("one", "two", "three")]
    for chapter in chapters:
        chapter.content = f"<p>This is chapter {chapter.title}.</p>"
    for chapter in reversed(chapters):
        made.add_item(chapter)
    made.spine = chapters
    made.add_item(epub.EpubNcx())
    epub.write_epub(str(path), made)
    return path.read_bytes()


def pdf(*pages: str, scanned: bool = False, **save) -> bytes:
    made = pymupdf.open()
    for text in pages:
        made.new_page().insert_textbox((50, 50, 545, 790), text, fontsize=14)
    if scanned:
        pictures, made = made, pymupdf.open()
        for page in pictures:
            sheet = made.new_page()
            sheet.insert_image(sheet.rect, pixmap=page.get_pixmap(dpi=150))
    return made.tobytes(**save)


@pytest.mark.parametrize(
    ("name", "content_type", "expected"),
    [
        ("plan.docx", WORD, InputModality.PDF_DOCUMENT),
        ("book.epub", "application/epub+zip", InputModality.PDF_DOCUMENT),
        ("notes.md", "text/markdown; charset=utf-8", InputModality.PDF_DOCUMENT),
        ("config.json", "application/json; charset=utf-8", InputModality.PDF_DOCUMENT),
        ("bot.py", "text/x-python; charset=utf-8", InputModality.PDF_DOCUMENT),
        ("Makefile", None, InputModality.PDF_DOCUMENT),
        ("bundle.zip", "application/zip", InputModality.UNKNOWN),
        ("photo.png", None, InputModality.SINGLE_IMAGE),
        ("clip.mp4", "video/mp4", InputModality.AUDIO_VIDEO_FILE),
        ("song.flac", None, InputModality.AUDIO_VIDEO_FILE),
        ("message.txt", "text/plain; charset=utf-8", InputModality.UNKNOWN),  # goes into the prompt instead
    ],
)
async def test_a_file_is_taken_for_what_it_is(name, content_type, expected) -> None:
    """The voice message flag is a method, so read as a value every file had it."""
    assert await map_item_to_modality(InputItem("attachment", upload(name, content_type=content_type), 0)) is expected


def test_a_voice_message_is_sound_whatever_its_name_says() -> None:
    note = upload("voice-message", content_type="application/octet-stream", duration_secs=2.0, waveform="AAAA")
    assert attachment_bucket(note) is AttachmentBucket.AUDIO


async def test_a_word_file_keeps_its_tables(router) -> None:
    text = await read(router, upload("plan.docx", word_file(), WORD))
    assert text == "Content of plan.docx:\nFerry times\nPier | Leaves | Price\nfour | nine 12\nBring a coat."


async def test_an_e_book_is_read_in_order(router, tmp_path) -> None:
    text = await read(router, upload("book.epub", book(tmp_path / "b.epub"), "application/epub+zip"))
    assert [text.index(f"chapter {name}") for name in ("one", "two", "three")] == sorted(text.index(f"chapter {name}") for name in ("one", "two", "three"))


async def test_code_and_misnamed_files_are_read_by_content(router) -> None:
    assert "x = 1" in await read(router, upload("bot.py", b"x = 1\n", "text/x-python; charset=utf-8"))
    assert "nine from pier four" in await read(router, upload("report.docx", pdf("The ferry leaves at nine from pier four. " * 4), WORD))


@pytest.mark.parametrize(
    ("attachment", "reason"),
    [
        (upload("bundle.zip", b"PK\x03\x04", "application/zip"), "bundle.zip: this type of file cannot be read"),
        (upload("old.doc", b"\xd0\xcf\x11\xe0\x00", "application/msword"), "Unsupported file type: .doc"),
        (upload("locked.pdf", pdf("secret", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="a", owner_pw="b"), "application/pdf"), "locked with a password"),
        (upload("empty.py", b"", "text/x-python"), "The file is empty"),
    ],
)
async def test_an_unreadable_file_says_why(router, attachment, reason) -> None:
    assert reason in await read(router, attachment)


async def test_a_file_that_unpacks_to_gigabytes_is_refused(router, monkeypatch) -> None:
    monkeypatch.setattr(document_ingest, "MAX_UNPACKED_BYTES", 1000)
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"0" * 5000)
    assert "too big to read" in await read(router, upload("bomb.docx", packed.getvalue(), WORD))


def slow_word_file(path: Path) -> Path:
    """A Word file of 0.1 MB with 40 MB inside: takes many seconds."""
    line = b"<w:p><w:r><w:t>hi</w:t></w:r></w:p>"
    with zipfile.ZipFile(io.BytesIO(word_file())) as fine, zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bomb:
        for name in fine.namelist():
            inside = fine.read(name)
            bomb.writestr(name, inside.replace(b"<w:body>", b"<w:body>" + line * 1_200_000) if name == "word/document.xml" else inside)
    return path


async def test_a_document_that_takes_too_long_is_given_up(tmp_path) -> None:
    with pytest.raises(ValueError, match="takes too long"):
        await document_parsers.read_apart(slow_word_file(tmp_path / "slow.docx"), ".docx", seconds=1)
    assert psutil.Process().children() == []


async def test_a_reader_is_kept_small_knows_no_keys_and_goes_with_its_reply(tmp_path, monkeypatch) -> None:
    """A file from a stranger is opened there: it must not fill the memory or find our keys."""
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-strangers")
    reading = asyncio.create_task(document_parsers.read_apart(slow_word_file(tmp_path / "slow.docx"), ".docx", seconds=30))
    limit = resource.RLIM_INFINITY
    async with asyncio.timeout(20):
        while limit == resource.RLIM_INFINITY:
            await asyncio.sleep(0.05)
            for reader in psutil.Process().children():
                limit, _ = resource.prlimit(reader.pid, resource.RLIMIT_AS)
    assert limit == document_parsers._MAX_MEMORY_BYTES
    assert "not-for-strangers" not in reader.environ().values()

    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert psutil.Process().children() == []


async def test_a_reader_that_breaks_down_is_not_quoted(router) -> None:
    """People got lines like "unknown error (<string>, line 0)"."""
    broken = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(word_file())) as fine, zipfile.ZipFile(broken, "w") as copy:
        for name in fine.namelist():
            copy.writestr(name, b"<w:broken" if name == "word/document.xml" else fine.read(name))
    assert "damaged, or too big once unpacked" in await read(router, upload("plan.docx", broken.getvalue(), WORD))


async def test_an_error_does_not_tell_where_our_files_are(tmp_path) -> None:
    (tmp_path / "cut.pdf").write_bytes(b"%PDF-1.7 cut off")
    with pytest.raises(ValueError, match="the file") as caught:
        await document_parsers.read_apart(tmp_path / "cut.pdf", ".pdf")
    assert str(tmp_path) not in str(caught.value)


async def test_a_very_long_file_is_cut_and_says_so(router, monkeypatch) -> None:
    monkeypatch.setattr(document_ingest, "MAX_PROMPT_CHARS", 1000)
    text = await read(router, upload("log.csv", b"word " * 800, "text/csv"))
    assert len(text) < 1200
    assert "Only the first 25% of this document fits here" in text


async def test_every_text_file_is_read(router) -> None:
    files = [upload("a.txt", b"first"), upload("b.txt", b"second"), upload("c.txt", b"")]
    assert await router._read_text_files(files) == "[a.txt]\nfirst\n\n[b.txt]\nsecond\n\n[c.txt: could not be read as text]"
    assert await router._read_text_files(files[:1]) == "first"


async def test_documents_are_parsed_off_the_event_loop(router, monkeypatch) -> None:
    """A big e-book takes seconds, and nobody else would get an answer meanwhile."""
    seen = []
    monkeypatch.setitem(document_parsers._READERS, ".txt", lambda path: (seen.append(threading.current_thread()), ("text", {}))[1])
    await read(router, upload("a.csv", b"a,b", "text/csv"))
    assert seen and seen[0] is not threading.main_thread()


async def test_an_unreadable_document_link_goes_to_the_page_reader(router, monkeypatch) -> None:
    link = SimpleNamespace(filename="paper.pdf")
    monkeypatch.setattr("bot.router.ingest_document_from_url", AsyncMock(return_value={"text": "", "metadata": {}, "error": "HTTP error 403"}))
    assert await router._handle_document_url("https://example.com/paper.pdf", link) == ""


@pytest.mark.parametrize("text", ["what does this say?", ""])
@pytest.mark.parametrize(
    "files",
    [
        [("config.json", b"MARK", "application/json; charset=utf-8")],
        [("bot.py", b"MARK", "text/x-python; charset=utf-8"), ("b.txt", b"other", "text/plain; charset=utf-8")],
        [("Makefile", b"MARK: all", None), ("b.txt", b"other", "text/plain; charset=utf-8")],
        [("report.pdf", pdf("MARK " + "and some more words on the page " * 5), "application/pdf")],
    ],
)
async def test_a_file_reaches_the_model_exactly_once(router, monkeypatch, text, files) -> None:
    """Several rules match a code file; it must not be read by two of them, or by none."""
    model = AsyncMock(return_value=BotAction(content="ok"))
    router._flow_process_text = router._invoke_text_flow = model
    monkeypatch.setattr("bot.router.brain_infer", model)
    message = MagicMock(spec=discord.Message, id=5, content=text, guild=None, reference=None, channel=MagicMock(spec=discord.DMChannel, id=7))
    message.author = MagicMock(spec=discord.User, id=42, bot=False)
    message.attachments = [upload(*file) for file in files]
    message.embeds, message.mentions, message.stickers, message.message_snapshots = [], [], [], []
    await router.dispatch_message(message)
    call = model.await_args
    prompt = str(call.kwargs.get("content") or call.args[0])
    assert model.await_count == 1
    assert prompt.count("MARK") == 1
    assert prompt.count("other") == len(files) - 1


# ── scanned PDFs ─────────────────────────────────────────────────────────────

SENTENCE = "The harbour master writes every name in a long book. "


def test_a_scan_without_tesseract_says_so(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(pdf_utils, "TESSERACT", None)
    (tmp_path / "s.pdf").write_bytes(pdf(SENTENCE * 3, scanned=True))
    assert "Tesseract" in pdf_utils.PDFProcessor().extract_all(tmp_path / "s.pdf")["error"]


def test_only_the_scanned_pages_are_recognised(monkeypatch, tmp_path) -> None:
    """A typed cover page hid a scan behind it: the file was not empty, so nothing was recognised."""
    made = pymupdf.open(stream=pdf("Cover page. " + SENTENCE * 3), filetype="pdf")
    made.insert_pdf(pymupdf.open(stream=pdf(SENTENCE, SENTENCE, scanned=True), filetype="pdf"))
    (tmp_path / "s.pdf").write_bytes(made.tobytes())
    asked = []
    monkeypatch.setattr(pdf_utils, "TESSERACT", "tesseract")
    monkeypatch.setattr(pdf_utils, "_read_scans", lambda doc, numbers: asked.extend(numbers) or {1: "scan one"})
    text = pdf_utils.PDFProcessor().extract_all(tmp_path / "s.pdf")["text"]
    assert asked == [1, 2]
    assert "Cover page" in text and "[Page 2]\nscan one" in text
    assert "[1 of the 3 pages are scans there was no time to read.]" in text


def test_tesseract_is_told_where_its_language_files_are(monkeypatch, tmp_path) -> None:
    """Entware's looks in the current folder, so on the NAS no scan could be read."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "share/tessdata").mkdir(parents=True)
    monkeypatch.setattr(pdf_utils, "TESSERACT", str(tmp_path / "bin/tesseract"))
    monkeypatch.delenv("TESSDATA_PREFIX", raising=False)
    assert pdf_utils._tesseract_env()["TESSDATA_PREFIX"] == str(tmp_path / "share/tessdata")


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="needs Tesseract")
def test_a_scan_is_read(tmp_path) -> None:
    (tmp_path / "s.pdf").write_bytes(pdf(SENTENCE * 3, "Page two. " + SENTENCE, scanned=True))
    result = pdf_utils.PDFProcessor().extract_all(tmp_path / "s.pdf")
    assert result["is_scanned"] and result["error"] is None
    assert "harbour master writes every name" in " ".join(result["text"].split()) and "[Page 2]\nPage two." in result["text"]
