"""Hold an upload that would feel like the last ones (growth spec 2026-11-03, rank 1).

YouTube does not monetize "generic or repetitive" content: videos that look templated or
"feel repetitive to viewers after watching several videos in a row" from one channel. The
recordings are already held to that by the catalog check (no recording of an earlier
package may return, see :mod:`.catalog`). This check covers the packaging: before any
render, the package's concept, visual world and titles are compared with the brand's
recent videos, newest first. Since the variety plan (2026-11-28 §1.1) that history is
channel memory (:func:`history_from_memory`: the brand's uploads and its runs still in
flight, never a cancelled run), and the windows are its settings:

* the same concept (case, spacing and punctuation ignored) as one of the last
  :attr:`VariationPolicy.window` videos is refused;
* the visual world of any of the last :attr:`VariationPolicy.visual_world_gap` videos is
  refused (P3 rotates the world over the same window, so this only fires when a brief
  names a recently used world), except a package of the same experiment: its treatments
  differ only in the experiment's factor, so they share the base genome's world;
* a title that differs from a title of the last :attr:`VariationPolicy.window` videos by
  at most one swapped word (a template fill) is refused;
* a title in the format (:func:`~media_factory.metadata.packaging.title_skeleton`) of the
  published title of one of the last :attr:`VariationPolicy.title_skeleton_window` videos
  is refused (plan §1.4: six formats with swapped words passed the word rule).

:func:`title_conflicts` is the title part alone, which an edited title is checked with.
A package stored before the fingerprint existed is counted, not compared.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from plm_platform.channel_memory import DEFAULT_WINDOWS, MemoryWindows, VideoMemory

from ..errors import MediaAssemblyError
from ..metadata.packaging import title_skeleton
from .catalog import CatalogAlbum

__all__ = [
    "DEFAULT_VARIATION_POLICY",
    "VariationPolicy",
    "check_upload_variation",
    "history_from_memory",
    "published_title",
    "title_conflicts",
    "variation_fingerprint",
    "variation_policy",
]


@dataclass(frozen=True, slots=True)
class VariationPolicy:
    version: str = "upload-variation-v2"
    window: int = DEFAULT_WINDOWS.titles
    visual_world_gap: int = DEFAULT_WINDOWS.world
    title_skeleton_window: int = DEFAULT_WINDOWS.title_skeleton
    max_title_word_difference: int = 2
    """Words in one title and not the other (both ways); 2 is one word swapped."""


DEFAULT_VARIATION_POLICY = VariationPolicy()


def variation_policy(windows: MemoryWindows) -> VariationPolicy:
    """The policy with channel memory's windows (titles, world, title skeleton)."""
    return VariationPolicy(window=windows.titles, visual_world_gap=windows.world,
                           title_skeleton_window=windows.title_skeleton)


_WORD = re.compile(r"[^\W_]+")


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def variation_fingerprint(*, concept: str, visual_world: str, titles: Sequence[str],
                          experiment_id: str | None = None,
                          policy: VariationPolicy = DEFAULT_VARIATION_POLICY) -> dict[str, Any]:
    """What this check compares, stored in the package's render report."""
    fingerprint: dict[str, Any] = {"policy_version": policy.version, "concept": concept,
                                   "visual_world": visual_world, "titles": list(titles)}
    if experiment_id is not None:
        fingerprint["experiment_id"] = experiment_id
    return fingerprint


def history_from_memory(rows: Sequence[VideoMemory]) -> tuple[CatalogAlbum, ...]:
    """Channel memory's videos that have a P6 package, as this check's history (newest
    first). A run not rendered yet has nothing to compare."""
    return tuple(CatalogAlbum(row.media_package_id, row.release_manifest_id, None,
                              variation=dict(row.variation) if row.variation else None)
                 for row in rows if row.media_package_id and row.release_manifest_id)


def published_title(variation: dict[str, Any]) -> str | None:
    """The title viewers saw: P7's (channel memory adds it), else the first one."""
    found = variation.get("published_title")
    if isinstance(found, str) and found:
        return found
    titles = variation.get("titles") or ()
    return str(titles[0]) if titles else None


def _recent(history: Sequence[CatalogAlbum], current_release_manifest_id: str | None,
            policy: VariationPolicy) -> tuple[list[CatalogAlbum], list[CatalogAlbum]]:
    earlier = [a for a in history if a.release_manifest_id != current_release_manifest_id]
    return earlier, [a for a in earlier if isinstance(a.variation, dict)][:policy.window]


def title_conflicts(title: str, history: Sequence[CatalogAlbum], *,
                    current_release_manifest_id: str | None = None,
                    policy: VariationPolicy = DEFAULT_VARIATION_POLICY) -> list[str]:
    """Why ``title`` is too like a recent video's (empty: it is not)."""
    _, recent = _recent(history, current_release_manifest_id, policy)
    words, skeleton = set(_words(title)), title_skeleton(title)
    found: list[str] = []
    for index, album in enumerate(recent):
        prior = album.variation or {}
        where = f"earlier package {album.media_package_id}"
        shown = published_title(prior)
        others = [str(t) for t in prior.get("titles") or ()]
        for other in (*others, *([shown] if shown and shown not in others else [])):
            if len(words ^ set(_words(other))) <= policy.max_title_word_difference:
                found.append(f"the title {title!r} is a template fill of {other!r} in {where}")
        if (index < policy.title_skeleton_window and shown
                and title_skeleton(shown) == skeleton):
            found.append(f"the title {title!r} repeats the format of {shown!r} in {where}, "
                         f"one of the last {policy.title_skeleton_window}")
    return found


def check_upload_variation(
    current: dict[str, Any], *, current_release_manifest_id: str,
    history: Sequence[CatalogAlbum], policy: VariationPolicy = DEFAULT_VARIATION_POLICY,
) -> dict[str, Any]:
    """Refuse a package too like the brand's recent videos; else report what was compared.

    ``history`` is newest first (as :func:`history_from_memory` gives it); a re-render of
    the same release is not an earlier upload."""
    earlier, recent = _recent(history, current_release_manifest_id, policy)
    concept = _words(str(current["concept"]))
    for index, album in enumerate(recent):
        prior = album.variation or {}
        where = f"earlier package {album.media_package_id}"
        if concept and _words(str(prior.get("concept", ""))) == concept:
            _refuse(f"the concept {current['concept']!r} repeats {where}")
        sibling = current.get("experiment_id") is not None and prior.get(
            "experiment_id") == current["experiment_id"]
        if index < policy.visual_world_gap and not sibling and prior.get(
                "visual_world") == current["visual_world"]:
            _refuse(f"the visual world {current['visual_world']!r} was used by {where}, "
                    f"one of the last {policy.visual_world_gap}")
    for title in current["titles"]:
        conflicts = title_conflicts(str(title), recent, policy=policy)
        if conflicts:
            _refuse(conflicts[0])
    return {"policy_version": policy.version, "compared_packages": len(recent),
            "unfingerprinted_packages": sum(1 for a in earlier if a.variation is None)}


def _refuse(message: str) -> None:
    raise MediaAssemblyError("upload_variation_insufficient",
                             f"{message}; change the concept, visual world or title",
                             ["playlist_concept"])
