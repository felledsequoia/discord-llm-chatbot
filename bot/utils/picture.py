"""Turn any picture into one that a model can take. [PA][REH]"""

from __future__ import annotations

import io

from PIL import Image, ImageOps

# What people post. Pillow knows 43 formats and tries them all, whatever a file is called, and
# most of its security holes are in the others. [SFT]
_READABLE = ("JPEG", "PNG", "WEBP", "GIF", "AVIF", "BMP", "TIFF", "ICO")
# A PNG of 0.7 MB can unpack to 2 GB. A JPEG is shrunk while it is read, so big photos are fine. [RM]
_MAX_PIXELS = 50_000_000
_SHRUNK_WHILE_READ = {"JPEG", "MPO"}
TooBigError = Image.DecompressionBombError

# The formats every vision model takes. AVIF, BMP and TIFF are refused as "corrupt", and a GIF
# can get an empty answer. [REH]
_ACCEPTED = {"JPEG", "PNG", "WEBP"}
_TURNED = 0x0112  # EXIF: how a photo has to be turned, when the camera stored it on its side
_ON_ITS_SIDE = {5, 6, 7, 8}
_PAPERS = (255, 128, 0)  # white, grey, black
_NEAR = 40  # shades closer than this to the paper cannot be told from it


def for_model(data: bytes, max_side: int) -> tuple[bytes, str]:
    """(bytes, media type) of the picture as a vision model should get it.

    A picture that is small, upright, opaque and in an accepted format comes back untouched.
    A big photo takes half a second, so call this in a thread. [PA]

    Raises TooBigError for too many pixels, and whatever Pillow raises for a broken file.
    """
    with _open(data) as img:
        fits = img.format in _ACCEPTED and max(img.size) <= max_side and img.getexif().get(_TURNED, 1) == 1
        if fits and not _is_see_through(img):
            return data, Image.MIME[img.format]
        return _to_jpeg(img, max_side, 85), "image/jpeg"


def for_edit(data: bytes, max_side: int, quality: int) -> tuple[bytes, int, int]:
    """(JPEG within *max_side*, width, height): the picture upright, and the size it had. As for_model."""
    with _open(data) as img:
        width, height = img.size[::-1] if img.getexif().get(_TURNED) in _ON_ITS_SIDE else img.size
        return _to_jpeg(img, max_side, quality), width, height


def _open(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data), formats=_READABLE)
    if img.format not in _SHRUNK_WHILE_READ and img.width * img.height > _MAX_PIXELS:
        raise TooBigError(f"{img.width}x{img.height} pixels")
    return img


def _is_see_through(img: Image.Image) -> bool:
    return img.has_transparency_data and img.convert("RGBA").getchannel("A").getextrema()[0] < 255


def _to_jpeg(img: Image.Image, max_side: int, quality: int) -> bytes:
    img.draft(None, (2 * max_side, 2 * max_side))  # read a big JPEG at half, a quarter or an eighth
    mode = "RGBA" if img.has_transparency_data else "RGB"
    picture = img if img.mode == mode else img.convert(mode)
    picture.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    picture = ImageOps.exif_transpose(picture)
    out = io.BytesIO()
    (_on_paper(picture) if mode == "RGBA" else picture).save(out, "JPEG", quality=quality)
    return out.getvalue()


def _on_paper(picture: Image.Image) -> Image.Image:
    """A see-through picture, on the paper that hides least of it.

    Models see transparent as black, and black writing on it disappears. [REH]
    """
    cover = picture.getchannel("A")
    solid = cover.point(lambda a: 255 if a >= 128 else 0)  # a faint shadow does not count
    shades = picture.convert("L").histogram(mask=solid)
    paper = min(_PAPERS, key=lambda shade: sum(shades[max(0, shade - _NEAR) : shade + _NEAR]))
    sheet = Image.new("RGB", picture.size, (paper, paper, paper))
    sheet.paste(picture, mask=cover)
    return sheet
