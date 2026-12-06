"""Human-readable track names for a playlist's chapters and tracklist (ADR-0044).

No title reaches P6 for a track: P3's track spec, P4's candidate and P5's manifest
(Seam C5) carry none. P6 names each track itself, deterministically from its track id:
``sha256(track id)`` picks a two-word name from a curated list that fits the
focus-music identity; a name already taken in the playlist moves to the next free one,
so no two tracks in one playlist share a name and the same playlist always gets the
same names.

Across the channel (owner 2026-12-06: five names repeated across seven videos, which
reads as machine-made under YouTube's inauthentic-content policy): ``taken`` maps the
names the brand's earlier videos already show to their song ids. A song that already
has a name keeps it; every other song skips those names.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Final

__all__ = ["track_names"]

_FIRST: Final[tuple[str, ...]] = (
    "Amber", "Graphite", "Quiet", "Steady", "Parallel", "Lucid", "Linear", "Silent",
    "Distant", "Late", "Clear", "Slow", "Deep", "Soft", "Cold", "Warm",
    "Hidden", "Open", "Long", "Low", "Still", "Northern", "Inner", "Half-Lit",
    "Pale", "Morning", "Even", "Measured", "Patient", "Narrow", "Wide", "Upper",
    "Second", "Early", "Gentle", "Clean", "Faint", "Level", "Blue", "Grey",
)
_SECOND: Final[tuple[str, ...]] = (
    "Circuit", "Draft", "Lattice", "Monolith", "Vector", "Pulse", "Grid", "Terminal",
    "Index", "Kernel", "Horizon", "Archive", "Signal", "Blueprint", "Atrium", "Compiler",
    "Workspace", "Frequency", "Meridian", "Protocol", "Threshold", "Orbit", "Relay", "Studio",
    "Margin", "Ledger", "Notebook", "Corridor", "Window", "Canal", "Lantern", "Harbor",
    "Field", "Current", "Tide", "Bridge", "Passage", "Station", "Desk", "Outline",
)
_NAMES: Final[tuple[str, ...]] = tuple(f"{a} {b}" for a in _FIRST for b in _SECOND)


def track_names(track_ids: Sequence[str], taken: Mapping[str, str] | None = None,
                ) -> list[str]:
    """One distinct name per track id, in order; the same ids and ``taken`` always get the
    same names. ``taken``: name -> the song id an earlier video of the channel showed it
    for."""
    taken = taken or {}
    kept = {song: name for name, song in taken.items()}
    free = [n for n in _NAMES if n not in taken]
    if len([t for t in track_ids if t not in kept]) > len(free):
        raise ValueError(f"{len(track_ids)} tracks exceed the {len(free)} names still free")
    names: list[str] = []
    for track_id in track_ids:
        if track_id in kept and kept[track_id] not in names:
            names.append(kept[track_id])
            continue
        index = int.from_bytes(hashlib.sha256(track_id.encode("utf-8")).digest()[:8], "big")
        index %= len(free)
        while free[index] in names:
            index = (index + 1) % len(free)
        names.append(free[index])
    return names
