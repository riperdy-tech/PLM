"""Picture prompts from the start of a project (owner 2026-12-21: "there's no need to wait
for song prompts, I can also work to provide the image thumbnails as well").

At the songs step the Studio writes a picture job for the run's experiment in
``<art inbox>/early_<experiment id>/``, in the same form as P6's (``job.json`` and
``PROMPTS.md``), so Claude writes its prompts and the owner saves A, B and C there while
the songs are made. When P6 builds the playlist and asks for pictures, the early job and
its images move into the package's folder (:func:`adopt`), and the owner only picks the
picture the video shows.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, Final

from .director import WINTER_SCENE, theme_scene

__all__ = ["WINTER_SCENE", "adopt", "adopted_into", "early_id", "write_early_job"]

EARLY_PREFIX: Final = "early_"
EARLY_ID: Final = re.compile(r"\Aearly_exp_[0-9a-f]{8,64}\Z")
_EXPERIMENT: Final = re.compile(r"\Aexp_[0-9a-f]{8,64}\Z")
_IMAGES: Final = (".png", ".jpg", ".jpeg", ".webp")
PICK_FILE: Final = "pick.txt"


def early_id(experiment_id: object) -> str | None:
    """The early job's folder name for an experiment (``None`` for an unusable id)."""
    text = str(experiment_id or "")
    return f"{EARLY_PREFIX}{text}" if _EXPERIMENT.match(text) else None


def write_early_job(inbox: Path, job_id: str, *, title: str, thumbnail_family: str | None,
                    visual_world: str, theme: str = "") -> Path:
    """The run's early picture job from the style guide's templates (written once; Claude
    may then rewrite its prompts, as for a package)."""
    from media_factory.thumbnail_art.guide import build_prompts, load_style_guide
    from media_factory.thumbnail_art.inbox import write_job

    guide = load_style_guide()
    prompts = build_prompts(guide, package_id=job_id, thumbnail_family=thumbnail_family,
                            visual_world=visual_world)
    extra = theme_scene(theme)
    if extra:
        prompts = [replace(p, prompt=f"{p.prompt} {extra}") for p in prompts]
    return write_job(inbox, package_id=job_id, title=title,
                     guide_version=guide.guide_version, prompts=prompts)


def _images(folder: Path) -> list[Path]:
    return [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in _IMAGES]


def _read(path: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def adopted_into(early: Path) -> str | None:
    """The package the early job moved into, or ``None`` while it is still the run's."""
    try:
        found = _read(early / "job.json").get("adopted_into")
    except (OSError, ValueError):
        return None
    return str(found) if found else None


def adopt(early: Path, package: Path, package_id: str) -> bool:
    """Move the early job into the package's folder: its prompts (Claude's, if written),
    the images and the pick. Only into a folder with no image yet, and only once; P6's own
    job is kept beside it as ``p6-job.json``. ``False`` when nothing was moved."""
    if adopted_into(early) or not (early / "job.json").is_file() \
            or not (package / "job.json").is_file() or _images(package):
        return False
    job = _read(early / "job.json")
    p6 = _read(package / "job.json")
    shutil.copy2(package / "job.json", package / "p6-job.json")
    moved = {**job, "media_package_id": package_id, "title": p6.get("title") or job.get("title"),
             "from_early": early.name}
    (package / "job.json").write_text(json.dumps(moved, indent=1, ensure_ascii=False),
                                      encoding="utf-8")
    md = early / "PROMPTS.md"
    if md.is_file():
        (package / "PROMPTS.md").write_text(
            md.read_text(encoding="utf-8").replace(early.name, package_id), encoding="utf-8")
    for path in [*_images(early), early / PICK_FILE]:
        if path.is_file():
            shutil.copy2(path, package / path.name)
    job["adopted_into"] = package_id
    (early / "job.json").write_text(json.dumps(job, indent=1, ensure_ascii=False),
                                    encoding="utf-8")
    return True
