"""Titles compared on their words *and* their format (variety plan 2026-11-28 §1.4).

Six formats with swapped activity words passed the old check (two words apart is
enough), so "Deep Work Music | Chillstep for Reading & Writing" followed "Deep Work Music
| Future Garage for Coding & Studying". A title may not repeat the format of the
published title of the last ``title_skeleton`` videos, nor be a template fill of a title
of the last ``titles`` videos; an edited title is checked again.
"""

from __future__ import annotations

from typing import Any

import pytest
from media_factory.errors import MediaAssemblyError
from media_factory.metadata.packaging import FORMATS, choose_titles, title_skeleton
from media_factory.playlist.catalog import CatalogAlbum
from media_factory.playlist.variation import (
    DEFAULT_VARIATION_POLICY,
    check_upload_variation,
    history_from_memory,
    title_conflicts,
    variation_fingerprint,
    variation_policy,
)
from plm_platform.channel_memory import MemoryWindows, VideoMemory

from tests.support.channel_memory_db import T0


def test_a_skeleton_is_the_format_with_its_slots_emptied() -> None:
    one = title_skeleton("Deep Work Music | Future Garage for Coding & Studying")
    two = title_skeleton("Deep Work Music | Chillstep for Reading & Writing")
    assert one == two == "deep work music {genre} for {a} {a}"
    assert title_skeleton("2 Hours of Piano & Synth for Deep Focus · No Vocals") == (
        "{length} of {genre} for {p} {f}")
    assert title_skeleton("104 Minutes of Retro Synth for Flow State · No Lyrics") == (
        title_skeleton("1 Hour of Chillstep for Productivity · Instrumental Only"))
    skeletons = {title_skeleton(f.format(genre="Chillstep", length="2 Hours", a="Coding",
                                         b="Reading", p="Deep Focus", f="No Vocals"))
                 for f in FORMATS}
    assert len(skeletons) == len(FORMATS)


def test_titles_avoid_the_formats_of_the_last_published_titles() -> None:
    used = ["Deep Work Music | Future Garage for Coding & Studying",
            "2 Hours of Chillstep for Deep Focus · No Vocals",
            "Focus Music for Reading & Writing — Retro Synth, No Lyrics"]
    made = choose_titles(genre="Minimal Electronic", length="2 Hours", seed="s",
                         recent_skeletons={title_skeleton(t) for t in used})
    assert len(made) == 3
    assert not {title_skeleton(t) for t in made} & {title_skeleton(t) for t in used}


def _album(n: int, titles: list[str], *, published: str | None = None,
           world: str = "w") -> CatalogAlbum:
    fingerprint = variation_fingerprint(concept=titles[0], visual_world=f"{world}_{n}",
                                        titles=titles)
    if published is not None:
        fingerprint["published_title"] = published
    return CatalogAlbum(f"pkg_{n}", f"rel_{n}", None, variation=fingerprint)


def _current(titles: list[str], world: str = "fresh") -> dict[str, Any]:
    return variation_fingerprint(concept=titles[0], visual_world=world, titles=titles)


def test_the_check_refuses_a_format_repeat_of_a_recent_published_title() -> None:
    history = [_album(1, ["Deep Work Music | Future Garage for Coding & Studying"])]
    with pytest.raises(MediaAssemblyError, match="format") as refused:
        check_upload_variation(
            _current(["Deep Work Music | Chillstep for Reading & Writing"]),
            current_release_manifest_id="rel_new", history=history)
    assert refused.value.code == "upload_variation_insufficient"
    # a format comes back after title_skeleton other videos
    older = [_album(n, [f"Unrelated title number {n}"]) for n in range(3)]
    check_upload_variation(_current(["Deep Work Music | Chillstep for Reading & Writing"]),
                           current_release_manifest_id="rel_new", history=[*older, *history])


def test_the_published_title_is_the_one_whose_format_counts() -> None:
    history = [_album(1, ["Deep Work Music | Future Garage for Coding & Studying"],
                      published="My own words for this one")]
    check_upload_variation(_current(["Deep Work Music | Chillstep for Reading & Writing"]),
                           current_release_manifest_id="rel_new", history=history)
    assert title_conflicts("My own words for this one again", history) != []


def test_windows_come_from_channel_memory() -> None:
    assert (DEFAULT_VARIATION_POLICY.window, DEFAULT_VARIATION_POLICY.visual_world_gap,
            DEFAULT_VARIATION_POLICY.title_skeleton_window) == (20, 5, 3)
    narrow = variation_policy(MemoryWindows(titles=2, world=1, title_skeleton=1))
    assert (narrow.window, narrow.visual_world_gap, narrow.title_skeleton_window) == (2, 1, 1)
    history = [_album(1, ["a b c d e"], world="x"), _album(2, ["f g h i j"], world="y")]
    check_upload_variation(_current(["q r s t u"], world="y_2"),
                           current_release_manifest_id="rel_new", history=history,
                           policy=narrow)
    with pytest.raises(MediaAssemblyError, match="visual world"):
        check_upload_variation(_current(["q r s t u"], world="x_1"),
                               current_release_manifest_id="rel_new", history=history,
                               policy=narrow)


def test_history_from_memory_keeps_videos_with_a_package() -> None:
    rows = [VideoMemory(state="in_flight", brand_id="b", at=T0),  # not rendered yet
            VideoMemory(state="in_flight", brand_id="b", at=T0, media_package_id="mp_2",
                        release_manifest_id="rel_2", variation={"titles": ["T"]}),
            VideoMemory(state="uploaded", brand_id="b", at=T0, media_package_id="mp_1",
                        release_manifest_id="rel_1", variation=None)]
    assert history_from_memory(rows) == (
        CatalogAlbum("mp_2", "rel_2", None, variation={"titles": ["T"]}),
        CatalogAlbum("mp_1", "rel_1", None, variation=None))
