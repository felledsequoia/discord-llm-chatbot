"""Every picture reaches the vision model small, upright, on paper and in a format it takes. [PA][REH]"""

from __future__ import annotations

import base64
import io
import threading

import pytest
from PIL import Image, ImageDraw, UnidentifiedImageError

from bot import openai_backend
from bot.exceptions import APIError
from bot.see import see_infer
from bot.utils import picture

RED, BLUE = (200, 0, 0), (0, 0, 200)


def _saved(image: Image.Image, fmt: str, **options) -> bytes:
    out = io.BytesIO()
    image.save(out, fmt, **options)
    return out.getvalue()


def _seen(data: bytes, max_side: int = 2048) -> tuple[Image.Image, str]:
    ready, media_type = picture.for_model(data, max_side)
    return Image.open(io.BytesIO(ready)).convert("RGB"), media_type


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_a_picture_that_is_fine_is_not_touched(fmt):
    data = _saved(Image.new("RGB", (80, 60), RED), fmt)
    ready, media_type = picture.for_model(data, 2048)
    assert ready is data
    assert media_type == f"image/{fmt.lower()}"


def test_an_opaque_picture_with_an_alpha_channel_is_not_touched():
    data = _saved(Image.new("RGBA", (80, 60), (*RED, 255)), "PNG")
    assert picture.for_model(data, 2048)[0] is data


def test_a_big_picture_is_shrunk_and_keeps_its_shape():
    seen, media_type = _seen(_saved(Image.new("RGB", (4000, 1000), RED), "JPEG"), max_side=2048)
    assert seen.size == (2048, 512)
    assert media_type == "image/jpeg"


@pytest.mark.parametrize("size", [(80, 60), (4000, 3000)])
def test_a_photo_stored_on_its_side_arrives_upright(size):
    """Phones store a portrait photo lying down, plus a note how to turn it. The note got lost."""
    photo = Image.new("RGB", size, RED)
    ImageDraw.Draw(photo).rectangle((0, 0, size[0] // 2, size[1]), fill=BLUE)  # the left half
    note = Image.Exif()
    note[0x0112] = 6  # turn a quarter to the right
    seen, _ = _seen(_saved(photo, "JPEG", exif=note))
    assert seen.height > seen.width
    top, bottom = seen.getpixel((seen.width // 2, 5)), seen.getpixel((seen.width // 2, seen.height - 5))
    assert top[2] > 150 > top[0]
    assert bottom[0] > 150 > bottom[2]


@pytest.mark.parametrize("ink", [0, 255, 128])
def test_writing_on_a_see_through_picture_stays_readable(ink):
    """Models see transparent as black: to them, black writing on it was an empty picture."""
    sheet = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    ImageDraw.Draw(sheet).rectangle((80, 30, 120, 70), fill=(ink, ink, ink, 255))
    seen, _ = _seen(_saved(sheet, "PNG"))
    writing, paper = seen.getpixel((100, 50))[0], seen.getpixel((5, 5))[0]
    assert abs(writing - paper) > 90


def test_black_and_white_writing_can_both_be_read():
    sheet = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    ImageDraw.Draw(sheet).rectangle((20, 30, 60, 70), fill=(0, 0, 0, 255))
    ImageDraw.Draw(sheet).rectangle((120, 30, 160, 70), fill=(255, 255, 255, 255))
    seen, _ = _seen(_saved(sheet, "PNG"))
    black, white, paper = (seen.getpixel(at)[0] for at in ((40, 50), (140, 50), (5, 5)))
    assert paper - black > 90
    assert white - paper > 90


@pytest.mark.parametrize("fmt", ["AVIF", "BMP", "TIFF", "GIF"])
def test_formats_that_models_refuse_become_jpeg(fmt):
    seen, media_type = _seen(_saved(Image.new("RGB", (80, 60), RED), fmt))
    assert media_type == "image/jpeg"
    assert seen.getpixel((40, 30))[0] > 150


def test_an_edit_gets_a_small_upright_picture_and_the_size_it_had():
    note = Image.Exif()
    note[0x0112] = 6
    ready, width, height = picture.for_edit(_saved(Image.new("RGB", (800, 600), RED), "JPEG", exif=note), 200, 90)
    assert (width, height) == (600, 800)
    assert Image.open(io.BytesIO(ready)).size == (150, 200)


@pytest.mark.parametrize("fmt", ["PCX", "TGA", "SGI", "PPM", "JPEG2000", "ICNS"])
def test_formats_nobody_posts_are_not_even_tried(fmt):
    """Most security holes in Pillow are in these, and it goes by the content, not by the name."""
    with pytest.raises(UnidentifiedImageError):
        picture.for_model(_saved(Image.new("RGB", (64, 64), RED), fmt), 2048)


def test_a_small_file_with_far_too_many_pixels_is_refused(monkeypatch):
    """A PNG of 0.7 MB can take 2 GB of memory. A JPEG is shrunk while it is read."""
    monkeypatch.setattr(picture, "_MAX_PIXELS", 1000)
    huge = Image.new("RGB", (80, 60), RED)
    with pytest.raises(picture.TooBigError):
        picture.for_model(_saved(huge, "PNG"), 2048)
    with pytest.raises(picture.TooBigError):
        picture.for_edit(_saved(huge, "PNG"), 511, 90)
    assert picture.for_model(_saved(huge, "JPEG"), 2048)[1] == "image/jpeg"


# --- the way to the model ---------------------------------------------------------------------


async def test_the_work_is_done_off_the_event_loop(tmp_path, monkeypatch):
    """One phone photo used to stop the whole bot for half a second."""
    workers = []

    def _prepare(data, _max_side):
        workers.append(threading.current_thread())
        return data, "image/png"

    monkeypatch.setattr(picture, "for_model", _prepare)
    path = tmp_path / "photo.png"
    path.write_bytes(b"photo")
    assert await openai_backend.get_base64_image(str(path)) == "data:image/png;base64," + base64.b64encode(b"photo").decode()
    assert workers
    assert threading.main_thread() not in workers


async def test_the_media_type_comes_from_the_picture_not_from_its_name(tmp_path):
    path = tmp_path / "attachment.jpg"  # every Discord attachment is saved under this ending
    path.write_bytes(_saved(Image.new("RGB", (80, 60), RED), "PNG"))
    assert (await openai_backend.get_base64_image(f"file://{path}")).startswith("data:image/png;base64,")


@pytest.mark.parametrize(
    ("data", "words"),
    [(b"\x00\x00\x00\x18ftypheic" + b"503" * 200, "format is not supported"), (_saved(Image.new("1", (9000, 9000)), "PNG"), "too large")],
)
async def test_a_picture_that_cannot_be_read_is_not_called_a_temporary_problem(tmp_path, monkeypatch, data, words):
    """The user was told to try again in a few minutes, for a file that can never work."""
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Describe the picture.")
    settings = {"VL_PROMPT_FILE": str(prompt), "OPENAI_API_BASE": "https://openrouter.ai/api/v1", "TEXT_BACKEND": "openai"}
    for module in ("bot.openai_backend", "bot.ai_backend", "bot.see"):
        monkeypatch.setattr(f"{module}.load_config", lambda: settings)
    photo = tmp_path / "photo.heic"
    photo.write_bytes(data)
    answer = await see_infer(str(photo), "What is this?")
    assert words in answer.content


async def test_an_unreadable_picture_is_not_worth_a_second_try(tmp_path):
    path = tmp_path / "photo.heic"
    path.write_bytes(b"no picture")
    with pytest.raises(APIError) as caught:
        await openai_backend.get_base64_image(str(path))
    assert caught.value.retryable is False
