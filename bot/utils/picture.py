"""Turn any picture into one that a vision model can read. [PA][REH]"""

from __future__ import annotations

import io

from PIL import Image, ImageOps

# The formats every vision model takes. AVIF, BMP and TIFF are refused as "corrupt", and a GIF
# can get an empty answer. [REH]
_ACCEPTED = {"JPEG", "PNG", "WEBP"}
_TURNED = 0x0112  # EXIF: how a photo has to be turned, when the camera stored it on its side
_PAPERS = (255, 128, 0)  # white, grey, black
_NEAR = 40  # shades closer than this to the paper cannot be told from it


def for_model(data: bytes, max_side: int) -> tuple[bytes, str]:
    """(bytes, media type) of the picture as a model should get it.

    A picture that is small, upright, opaque and in an accepted format comes back untouched.
    A big photo takes half a second, so call this in a thread. [PA]
    """
    with Image.open(io.BytesIO(data)) as img:
        see_through = img.has_transparency_data and img.convert("RGBA").getchannel("A").getextrema()[0] < 255
        if img.format in _ACCEPTED and max(img.size) <= max_side and not see_through and img.getexif().get(_TURNED, 1) == 1:
            return data, Image.MIME[img.format]
        picture = img.convert("RGBA") if see_through else img if img.mode == "RGB" else img.convert("RGB")
        picture.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        picture = ImageOps.exif_transpose(picture)
        out = io.BytesIO()
        (_on_paper(picture) if see_through else picture).save(out, "JPEG", quality=85)
    return out.getvalue(), "image/jpeg"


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
