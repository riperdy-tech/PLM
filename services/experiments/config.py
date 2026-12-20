"""P3 settings: deployment values come from `plm_platform.config`; these are P3's knobs.

Constructed from code defaults plus explicit overrides — P3 never reads `os.environ`.
Version strings live here once and are copied onto experiments and packages.
"""

from __future__ import annotations

from dataclasses import dataclass

from plm_platform.config import Settings

__all__ = [
    "MANUAL_SUPPLY_VAR",
    "MANUAL_TRACK_SECONDS",
    "ExperimentsSettings",
    "load_experiments_settings",
]


@dataclass(frozen=True, slots=True)
class ExperimentsSettings:
    platform: Settings | None = None
    engine_version: str = "p3-v1"
    genome_version: str = "p3-genome-v1"
    experiment_version: str = "p3-exp-v1"
    materializer_version: str = "p3-mat-v1"
    manual_supply: bool = False
    """The owner makes every song by hand (D10, 2026-10-31): design the control package
    only (no treatments) and ask for one candidate per track, so a run needs one song
    per track instead of four."""


MANUAL_SUPPLY_VAR = "PLM_EXPERIMENTS_MANUAL_SUPPLY"

MANUAL_TRACK_SECONDS = (60, 600)
"""Per-song range P5 enforces under manual supply. Suno sets each song's length and the
import is unedited, so the genome's narrow range would reject usable songs; P6 still
fits the playlist to its declared range by choosing tracks (owner, 2026-10-31). Widened
from 1:30-5:00 to 1:00-10:00 (owner, 2026-12-20): a real 1:28 song and an 8:01 song
were refused although the video's total length was fine."""


def load_experiments_settings(
    *, platform: Settings | None = None, **overrides: object
) -> ExperimentsSettings:
    """Build P3 settings; unknown keyword overrides raise (a typo must not pass silently)."""
    unknown = set(overrides) - set(ExperimentsSettings.__dataclass_fields__)
    if unknown:
        raise TypeError(f"unknown experiments settings: {sorted(unknown)}")
    return ExperimentsSettings(platform=platform, **overrides)  # type: ignore[arg-type]
