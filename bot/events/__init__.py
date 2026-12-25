"""Event handlers and utilities for the Discord bot.

This package exposes minimal utilities used by tests (`has_image_attachments`,
`get_image_urls`) and re-exports `setup_command_error_handler`.
"""

from .command_error_handler import setup_command_error_handler

# --- Minimal image attachment utilities (duplicated here to avoid import cycles) ---
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}


def _attachment_is_image(att) -> bool:
    try:
        ctype = getattr(att, "content_type", None)
        if isinstance(ctype, str) and ctype.lower().startswith("image/"):
            return True
        name = getattr(att, "filename", "") or ""
        import os

        _, ext = os.path.splitext(name.lower())
        return ext in IMAGE_EXTS
    except (AttributeError, TypeError, ValueError):
        return False


def has_image_attachments(message) -> bool:
    atts = getattr(message, "attachments", None) or []
    return any(_attachment_is_image(att) for att in atts)


def get_image_urls(message) -> list:
    urls = []
    for att in getattr(message, "attachments", None) or []:
        if _attachment_is_image(att):
            url = getattr(att, "url", None)
            if url:
                urls.append(url)
    return urls


__all__ = [
    "get_image_urls",
    "has_image_attachments",
    "setup_command_error_handler",
]
