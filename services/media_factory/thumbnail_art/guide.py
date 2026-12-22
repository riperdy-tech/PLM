"""The thumbnail style guide and the image prompts written from it (owner decision 2026-11-04).

P6 cannot draw a thumbnail that wins clicks: its own artwork is Pillow shapes. The owner
makes each package's thumbnails in an image model (Nano Banana Pro) from three prompts
P6 writes here. ``styles.json`` holds the styles the 2026-11-04 trend scan found winning
in the focus-music niche, with the scan ranks each one came from, the rules every image
keeps, and one scene per visual world. It is reviewed against each new scan
(``scripts/thumbnail_trend_scan.py``); its ``guide_version`` is recorded on every job.

Variant A uses the style P2 chose for the package (its ``thumbnail_family``), so P2 can
learn from it; B and C use two other styles, each of a different ``look`` from A and
from each other (an open-view room, a neon city, monumental scale, ...), with three
different phrases, so a YouTube "Test & Compare" run tests genuinely different pictures
(guide 2026-11-05: three variants of one dark room taught nothing). Every choice is a
stable hash of the package id: the same package always gets the same prompts.

Guide 2026-12-18 (outside review): a prompt is the scene only. It asks for no text, and the
guide's rules are not appended (meta-instructions and "no X" lists made sterile images);
the rules go to the art director as context instead. Each style names a ``text_zone``, the
clean area its scene keeps open, where the import draws the phrase (``overlay.py``), so
the clean image is also the video's still picture.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

__all__ = ["ART_VARIANTS", "DEFAULT_STYLE", "GUIDE_PATH", "TEXT_ZONES", "ArtPrompt",
           "StyleGuide", "build_prompts", "load_style_guide"]

GUIDE_PATH: Final[Path] = Path(__file__).with_name("styles.json")
ART_VARIANTS: Final[tuple[str, ...]] = ("art_a", "art_b", "art_c")
DEFAULT_STYLE: Final[str] = "cinematic_workspace_vista"
"""Variant A's style when P2 names none or one the guide does not hold: the scan's
most frequent winner (11 of the top 30)."""
TEXT_ZONES: Final[tuple[str, ...]] = ("upper_left", "upper_right", "top")
"""Where the import may draw a picture's phrase (the area its scene keeps clean)."""


@dataclass(frozen=True, slots=True)
class ArtPrompt:
    variant_key: str
    style_id: str
    text: str
    prompt: str
    text_zone: str


@dataclass(frozen=True, slots=True)
class StyleGuide:
    guide_version: str
    rules: tuple[str, ...]
    styles: dict[str, dict[str, Any]]
    worlds: dict[str, dict[str, str]]
    default_world: dict[str, str]
    meme_backgrounds: tuple[str, ...]


def load_style_guide(path: Path = GUIDE_PATH) -> StyleGuide:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if raw.get("schema_version") != "thumbnail-styles-v1":
        raise ValueError(f"{path}: unknown style guide schema {raw.get('schema_version')!r}")
    styles = raw["styles"]
    if DEFAULT_STYLE not in styles or len(styles) < len(ART_VARIANTS):
        raise ValueError(f"{path}: needs {DEFAULT_STYLE} and at least three styles")
    for style_id, style in styles.items():
        if not style.get("texts") or style.get("text_zone") not in TEXT_ZONES:
            raise ValueError(f"{path}: style {style_id} needs texts and a text_zone of "
                             f"{', '.join(TEXT_ZONES)}")
    return StyleGuide(
        guide_version=str(raw["guide_version"]), rules=tuple(raw["rules"]), styles=styles,
        worlds=raw["worlds"], default_world=raw["default_world"],
        meme_backgrounds=tuple(raw["meme_backgrounds"]),
    )


def _pick(options: list[str] | tuple[str, ...], *parts: str) -> str:
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).digest()
    return options[int.from_bytes(digest[:4], "big") % len(options)]


def _look(guide: StyleGuide, style_id: str) -> str:
    return str(guide.styles[style_id].get("look") or style_id)


def _composition(guide: StyleGuide, style_id: str) -> str:
    """Broad camera-scale family (interior_room / monumental_scale / closeup_or_transit)
    so A, B and C never collapse into three desk-by-window rooms."""
    return str(guide.styles[style_id].get("composition") or _look(guide, style_id))


def build_prompts(guide: StyleGuide, *, package_id: str, thumbnail_family: str | None,
                  visual_world: str) -> list[ArtPrompt]:
    """Three prompts, one per art variant, each a different style and composition scale."""
    first = thumbnail_family if thumbnail_family in guide.styles else DEFAULT_STYLE
    others = sorted((s for s in guide.styles if s != first),
                    key=lambda s: hashlib.sha256(f"{package_id}|{s}".encode()).hexdigest())
    chosen = [first]
    for style_id in others:  # pass 1: distinct composition family AND distinct look
        if (len(chosen) < len(ART_VARIANTS)
                and _composition(guide, style_id) not in {_composition(guide, c) for c in chosen}
                and _look(guide, style_id) not in {_look(guide, c) for c in chosen}):
            chosen.append(style_id)
    for style_id in others:  # pass 2: distinct look fallback (custom guides)
        if len(chosen) < len(ART_VARIANTS) and _look(guide, style_id) not in {
                _look(guide, c) for c in chosen}:
            chosen.append(style_id)
    for style_id in others:  # pass 3: any remaining unused style
        if len(chosen) < len(ART_VARIANTS) and style_id not in chosen:
            chosen.append(style_id)
    world = guide.worlds.get(visual_world, guide.default_world)
    prompts: list[ArtPrompt] = []
    used: set[str] = set()
    for variant_key, style_id in zip(ART_VARIANTS, chosen, strict=False):
        style = guide.styles[style_id]
        fresh = [t for t in style["texts"] if t.casefold() not in used] or style["texts"]
        text = _pick(fresh, package_id, style_id, "text")
        used.add(text.casefold())
        scene = style["prompt"].format(
            accent=world.get("accent", ""), vista=world["vista"],
            object=_pick(style.get("objects") or ["a plain unbranded desk lamp"],
                         package_id, style_id, "object"),
            background=_pick(guide.meme_backgrounds, package_id, "background"))
        prompts.append(ArtPrompt(
            variant_key=variant_key, style_id=style_id, text=text, prompt=scene,
            text_zone=style["text_zone"]))
    return prompts
