"""What kind of file is this? One rule for Discord attachments and for links."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from .utils.logging import get_logger

if TYPE_CHECKING:
    import discord

logger = get_logger(__name__)


class AttachmentBucket(Enum):
    """Classification buckets for attachments."""

    AUDIO = auto()  # Audio files and voice messages → STT
    VIDEO = auto()  # Video files → STT
    DOC = auto()  # Documents (PDF, Word, e-book, text) → document_ingest
    IMAGE = auto()  # Images → VL
    TXT_PROMPT = auto()  # .txt files → Append to prompt
    OTHER = auto()  # Unsupported types


@dataclass
class ClassifiedAttachment:
    """An attachment with its assigned bucket."""

    attachment: discord.Attachment
    bucket: AttachmentBucket
    filename: str
    content_type: str
    size: int


_MIME_FAMILIES = {"audio": AttachmentBucket.AUDIO, "video": AttachmentBucket.VIDEO, "image": AttachmentBucket.IMAGE}

_MIME_BUCKETS = {
    "application/ogg": AttachmentBucket.AUDIO,  # Discord voice notes
    "video/webm": AttachmentBucket.AUDIO,  # often only an Opus sound track
    "application/pdf": AttachmentBucket.DOC,
    "application/msword": AttachmentBucket.DOC,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": AttachmentBucket.DOC,
    "application/vnd.ms-excel": AttachmentBucket.DOC,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": AttachmentBucket.DOC,
    "application/vnd.oasis.opendocument.text": AttachmentBucket.DOC,
    "application/epub+zip": AttachmentBucket.DOC,
    "application/rtf": AttachmentBucket.DOC,
    "text/rtf": AttachmentBucket.DOC,
    "text/markdown": AttachmentBucket.DOC,
    "text/x-markdown": AttachmentBucket.DOC,
}

_EXTENSION_BUCKETS = {
    extension: bucket
    for bucket, extensions in {
        AttachmentBucket.AUDIO: ".mp3 .wav .ogg .opus .m4a .aac .flac .wma .webm .oga",
        AttachmentBucket.VIDEO: ".mp4 .mov .mkv .avi .m4v .flv .wmv .mpg .mpeg",
        AttachmentBucket.IMAGE: ".jpg .jpeg .png .gif .webp .bmp .svg .ico .tiff .tif",
        AttachmentBucket.DOC: ".pdf .doc .docx .odt .epub .rtf .md .markdown .xls .xlsx",
        AttachmentBucket.TXT_PROMPT: ".txt",
    }.items()
    for extension in extensions.split()
}

_WEB_PAGE_MIMES = frozenset({"text/html", "application/xhtml+xml"})


def _mime_root(content_type: str | None) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def classify_mime_and_extension(content_type: str | None, filename_or_path: str | None) -> AttachmentBucket:
    """The bucket for a file or a link: by MIME type, else by file extension."""
    mime = _mime_root(content_type)
    extension = PurePosixPath((filename_or_path or "").split("?", 1)[0].lower()).suffix
    return _MIME_BUCKETS.get(mime) or _MIME_FAMILIES.get(mime.split("/", 1)[0]) or _EXTENSION_BUCKETS.get(extension) or (AttachmentBucket.DOC if mime == "text/plain" else AttachmentBucket.OTHER)


def is_web_page_mime(content_type: str | None) -> bool:
    """True for an HTML page, which the page reader handles."""
    return _mime_root(content_type) in _WEB_PAGE_MIMES


def is_voice_message(attachment: Any) -> bool:
    """Discord's voice message flag. It is a method: read without a call it is always true. [IV]"""
    flag = getattr(attachment, "is_voice_message", None)
    return callable(flag) and flag() is True


def attachment_bucket(attachment: Any) -> AttachmentBucket:
    """The bucket for a Discord attachment."""
    if is_voice_message(attachment):
        return AttachmentBucket.AUDIO
    content_type = getattr(attachment, "content_type", None) or ""
    bucket = classify_mime_and_extension(content_type, getattr(attachment, "filename", None))
    if bucket is AttachmentBucket.OTHER:
        # Code, data, a saved page: the document reader looks inside. Behind a link these are for the page reader.
        mime = _mime_root(content_type)
        if mime.startswith("text/") or "charset=" in content_type or mime in {"", "application/octet-stream"}:
            return AttachmentBucket.DOC
    return bucket


def classify_attachment(attachment: discord.Attachment) -> ClassifiedAttachment:
    """Classify one attachment, and log it."""
    found = ClassifiedAttachment(
        attachment=attachment,
        bucket=attachment_bucket(attachment),
        filename=getattr(attachment, "filename", None) or "",
        content_type=getattr(attachment, "content_type", None) or "",
        size=getattr(attachment, "size", None) or 0,
    )
    detail = {"filename": found.filename[:100], "content_type": found.content_type, "size": found.size, "bucket": found.bucket.name}
    logger.info("attach.classify", extra={"subsys": "attach", "event": "attach.classify", "detail": detail})
    return found


def classify_attachments(attachments: list[discord.Attachment]) -> list[ClassifiedAttachment]:
    """Classify every attachment on its own, in the same order."""
    return [classify_attachment(attachment) for attachment in attachments or []]


def get_by_bucket(classified: list[ClassifiedAttachment], bucket: AttachmentBucket) -> list[ClassifiedAttachment]:
    """Filter classified attachments by bucket."""
    return [c for c in classified if c.bucket == bucket]
