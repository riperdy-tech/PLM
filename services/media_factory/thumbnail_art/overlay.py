"""The phrase drawn onto a clean thumbnail image (guide 2026-12-18, outside review).

Nano Banana Pro makes the picture with no text, so the same clean image can be the
video's still picture. At import the thumbnail gets its phrase here: a soft dark
gradient over the picture's text zone, then the phrase in bold condensed capitals
(Bebas Neue, SIL Open Font License, ``fonts/OFL.txt``), pure white with a soft shadow and
no outline (no winner of the 2026-11-04 scan has outlined text).

The text is about a third of the frame wide, but never more than :data:`HEIGHT_CAP` of
its height (a short phrase in a narrow face would otherwise grow huge). The ``top`` zone
takes one centred line; ``upper_left`` and ``upper_right`` may stack two or more words on
two lines, when that gives the larger letters.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from PIL import Image, ImageDraw, ImageFilter, ImageFont

__all__ = ["FONT_PATH", "HEIGHT_CAP", "add_text"]

FONT_PATH: Final[Path] = Path(__file__).with_name("fonts") / "BebasNeue-Regular.ttf"
WIDTH_SHARE: Final[float] = 0.34
HEIGHT_CAP: Final[float] = 0.27
"""The most of the frame's height the whole text block may take."""
_MARGIN: Final[float] = 0.05
_SCRIM_ALPHA: Final[int] = 128
"""The scrim's darkest point: black at about 50% opacity, fading to none."""
_SHADOW_ALPHA: Final[float] = 0.35
_GAP: Final[float] = 0.12
"""Space between two lines, in font sizes."""


def _layouts(phrase: str, zone: str) -> list[list[str]]:
    """One line, and for a side zone with two or more words also two balanced lines."""
    words = phrase.upper().split()
    layouts = [[" ".join(words)]]
    if zone != "top" and len(words) >= 2:
        cut = min(range(1, len(words)), key=lambda n: max(len(" ".join(words[:n])),
                                                          len(" ".join(words[n:]))))
        layouts.append([" ".join(words[:cut]), " ".join(words[cut:])])
    return layouts


def _block(font: ImageFont.FreeTypeFont, lines: list[str]) -> tuple[int, int]:
    boxes = [font.getbbox(line) for line in lines]
    width = max(box[2] - box[0] for box in boxes)
    height = sum(box[3] - box[1] for box in boxes) + round(_GAP * font.size) * (len(lines) - 1)
    return round(width), round(height)


def _scrim(size: tuple[int, int], zone: str) -> Image.Image:
    width, height = size
    mask = Image.new("L", size, 0)
    if zone == "top":
        reach = round(height * 0.4)
        ramp = Image.linear_gradient("L").resize((1, reach)).transpose(
            Image.Transpose.FLIP_TOP_BOTTOM)
        mask.paste(ramp.point(lambda v: v * _SCRIM_ALPHA // 255).resize((width, reach)), (0, 0))
    else:
        reach = round(width * 0.45)
        # rotated, the gradient runs dark-to-light from the right edge
        ramp = Image.linear_gradient("L").rotate(90, expand=True).resize((reach, 1))
        ramp = ramp.point(lambda v: v * _SCRIM_ALPHA // 255).resize((reach, height))
        if zone == "upper_right":
            mask.paste(ramp, (width - reach, 0))
        else:
            mask.paste(ramp.transpose(Image.Transpose.FLIP_LEFT_RIGHT), (0, 0))
    return mask


def _fit(lines: list[str], width: int, height: int) -> ImageFont.FreeTypeFont:
    """The largest font that keeps ``lines`` within the width share and the height cap."""
    probe_w, probe_h = _block(ImageFont.truetype(str(FONT_PATH), 100), lines)
    size = max(8, int(100 * min(WIDTH_SHARE * width / probe_w, HEIGHT_CAP * height / probe_h)))
    font = ImageFont.truetype(str(FONT_PATH), size)
    while size > 8 and _block(font, lines)[1] > HEIGHT_CAP * height:
        size -= 1
        font = ImageFont.truetype(str(FONT_PATH), size)
    return font


def add_text(image: Image.Image, phrase: str, zone: str) -> Image.Image:
    """``image`` (RGB) with ``phrase`` drawn in ``zone`` (``upper_left``, ``upper_right``
    or ``top``); the same size."""
    width, height = image.size
    lines, font = max(((lines, _fit(lines, width, height)) for lines in _layouts(phrase, zone)),
                      key=lambda pair: pair[1].size)
    size = font.size

    out = Image.composite(Image.new("RGB", image.size), image.convert("RGB"),
                          _scrim(image.size, zone))
    text = Image.new("L", image.size, 0)
    draw = ImageDraw.Draw(text)
    margin = round(_MARGIN * width)
    y = round(_MARGIN * 1.2 * height)
    for line in lines:
        left, top, right, bottom = font.getbbox(line)
        line_w = right - left
        x = {"top": (width - line_w) // 2, "upper_right": width - margin - line_w}.get(
            zone, margin)
        draw.text((x - left, y - top), line, font=font, fill=255)
        y += round(bottom - top) + round(_GAP * size)

    shadow = text.filter(ImageFilter.GaussianBlur(radius=width / 64))
    shadow = shadow.transform(image.size, Image.Transform.AFFINE,
                              (1, 0, 0, 0, 1, -round(size * 0.04)))
    out = Image.composite(Image.new("RGB", image.size),
                          out, shadow.point(lambda v: int(v * _SHADOW_ALPHA)))
    return Image.composite(Image.new("RGB", image.size, (255, 255, 255)), out, text)
