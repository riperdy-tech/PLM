"""The owner's thumbnail art inbox: one folder per package waiting for art.

``PLM_THUMBNAIL_ART_INBOX`` names the inbox. When it is set, a package P6 renders
is not offered for publishing with P6's own drawn thumbnails: it waits at
``awaiting_thumbnail_art`` and P6 writes ``<inbox>/<media_package_id>/``:

* ``PROMPTS.md``: three Nano Banana Pro prompts for the owner to paste, and where to
  save each image (``A.png``, ``B.png``, ``C.png``; JPEG or WebP also accepted);
* ``job.json``: the same prompts and their styles, as the import reads them;
* ``pick.txt`` (written by the Studio when the owner chooses): the letter of the image
  that is the video's picture and the first thumbnail; absent, it is A.

``plm media thumbnail-import`` then checks every image (:func:`check_image`) and,
only when all three pass, renders the video as the picked image held still and releases the
package with them. Unset, P6
publishes its own drawn thumbnails as before (development and tests).
"""

from __future__ import annotations

import io
import json
import os
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any, Final

from PIL import Image, ImageStat, UnidentifiedImageError

from .guide import ArtPrompt
from .overlay import add_text

__all__ = ["INBOX_VAR", "JOB_FILE", "MAX_BYTES", "ArtCheck", "art_inbox", "check_image",
           "find_art", "read_job", "write_job"]

INBOX_VAR: Final[str] = "PLM_THUMBNAIL_ART_INBOX"
JOB_FILE: Final[str] = "job.json"
SIZE: Final[tuple[int, int]] = (1280, 720)
MAX_BYTES: Final[int] = 2 * 1024 * 1024
"""YouTube's custom-thumbnail limit."""
_ASPECT_TOLERANCE: Final[float] = 0.02
_MIN_DETAIL: Final[float] = 8.0
"""Below this per-channel standard deviation the image is a flat fill, not artwork."""
_SUFFIXES: Final[tuple[str, ...]] = (".png", ".jpg", ".jpeg", ".webp")


def art_inbox(env: Mapping[str, str] | None = None) -> Path | None:
    raw = (os.environ if env is None else env).get(INBOX_VAR, "").strip()
    return Path(raw) if raw else None


def _letter(variant_key: str) -> str:
    return variant_key.removeprefix("art_").upper()


def write_job(inbox: Path, *, package_id: str, title: str, guide_version: str,
              prompts: list[ArtPrompt], rewrite: bool = False) -> Path:
    """Write the package's job folder once; an existing job is never rewritten, so the
    prompts the owner is already working from stay the ones the import expects.

    ``rewrite`` (the owner's choice, e.g. after a new style guide) replaces the prompts of
    a job whose art is not imported yet; images already saved for the old prompts are
    moved with the owner's ``pick.txt`` to ``previous-<old guide version>/`` (``-2``,
    ``-3``... when that exists), never deleted or overwritten, so a stale image or pick
    cannot be imported against the new prompts."""
    folder = inbox / package_id
    job_path = folder / JOB_FILE
    if job_path.is_file():
        if not rewrite:
            return folder
        old_version = str(read_job(folder).get("guide_version") or "unknown")
        # The pick chose among the images moved aside, so it goes with them.
        saved = [p for p in folder.iterdir()
                 if p.is_file() and (p.suffix.lower() in _SUFFIXES or p.name == PICK_FILE)]
        if saved:
            keep = folder / f"previous-{old_version}"
            n = 1
            while keep.exists():  # an earlier rewrite of this version: never overwrite it
                n += 1
                keep = folder / f"previous-{old_version}-{n}"
            keep.mkdir()
            for path in saved:
                path.replace(keep / path.name)
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"# Thumbnails for: {title}", "",
             f"Package `{package_id}`, style guide {guide_version}.", "",
             "Paste each prompt into Nano Banana Pro (16:9). Save the image you like into "
             "this folder under the name shown (PNG, JPEG or WebP, at least 1280 px wide), "
             "then run `plm media thumbnail-import " + package_id + "`. The images have "
             "no text: the import adds each picture's phrase to its thumbnail. Image A is "
             "also the video's picture (without the phrase), held still for the whole "
             "video, so save it at full size (1920 px wide or more).", ""]
    for p in prompts:
        lines += [f"## {_letter(p.variant_key)}.png: {p.style_id} (text: \"{p.text}\")", "",
                  "```", p.prompt, "```", ""]
    (folder / "PROMPTS.md").write_text("\n".join(lines), encoding="utf-8")
    job_path.write_text(json.dumps({
        "media_package_id": package_id, "title": title, "guide_version": guide_version,
        "variants": [asdict(p) for p in prompts],
    }, indent=1, ensure_ascii=False), encoding="utf-8")
    return folder


def read_job(folder: Path) -> dict[str, Any]:
    job: dict[str, Any] = json.loads((folder / JOB_FILE).read_text(encoding="utf-8"))
    return job


PICK_FILE = "pick.txt"


def read_pick(folder: Path) -> str | None:
    """The letter the owner picked for the video and first thumbnail (``"B"``), or
    ``None`` when the owner has not chosen (the import then uses A)."""
    path = folder / PICK_FILE
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8").strip().upper() or None


def find_art(folder: Path, variant_key: str) -> Path | None:
    """``A.png`` (or ``a.jpg``, ``art_a.webp``...) for ``art_a``; ``None`` if absent."""
    stems = {_letter(variant_key).lower(), variant_key.lower()}
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.stem.lower() in stems and path.suffix.lower() in _SUFFIXES:
            return path
    return None


class ArtCheck:
    """One image's check: ``problem`` names why it is refused, else ``data`` is the
    1280x720 image to upload and ``content_type`` its type."""

    def __init__(self, problem: str | None, data: bytes = b"",
                 content_type: str = "", source_width: int = 0) -> None:
        self.problem = problem
        self.data = data
        self.content_type = content_type
        self.source_width = source_width
        """The owner's original width (the still video is rendered from the original)."""


def check_image(raw: bytes, *, phrase: str | None = None,
                zone: str | None = None) -> ArtCheck:
    """Accept a 16:9 image at least 1280 px wide that is not a flat fill; resize it to
    1280x720, draw ``phrase`` in ``zone`` when both are given (guide 2026-12-18: the image
    itself has no text) and keep it under YouTube's 2 MB (PNG, else JPEG)."""
    try:
        opened = Image.open(io.BytesIO(raw))
        opened.load()
    except (UnidentifiedImageError, OSError):
        return ArtCheck("not a readable PNG, JPEG or WebP image")
    except Image.DecompressionBombError:
        return ArtCheck("too large to decode safely (over Pillow's pixel limit)")
    width, height = opened.size
    if abs(width / height - 16 / 9) > _ASPECT_TOLERANCE * 16 / 9:
        return ArtCheck(f"{width}x{height} is not 16:9")
    if width < SIZE[0]:
        return ArtCheck(f"{width} px wide; at least {SIZE[0]} px is needed")
    image = opened.convert("RGB")
    if max(ImageStat.Stat(image).stddev) < _MIN_DETAIL:
        return ArtCheck("the image is a flat fill, not artwork")
    if image.size != SIZE:
        image = image.resize(SIZE, Image.Resampling.LANCZOS)
    if phrase and zone:
        image = add_text(image, phrase, zone)
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    if out.tell() <= MAX_BYTES:
        return ArtCheck(None, out.getvalue(), "image/png", width)
    for quality in (92, 85, 75):
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=quality)
        if out.tell() <= MAX_BYTES:
            return ArtCheck(None, out.getvalue(), "image/jpeg", width)
    return ArtCheck("over 2 MB even as JPEG")
