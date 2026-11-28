"""The owner's listening labels for song pairs (variety plan phase 3, 2026-11-29).

The sound checks measure songs (:mod:`.song_features`) but their thresholds are untuned.
The owner listens to about 40 song pairs in the Studio and says whether each pair sounds
similar or different, overall and by aspect (the axes of :mod:`.listening_review`:
rhythm, melody, instrumentation, structure). ``plm media fit-sound-policy`` then fits the
thresholds to these labels (:mod:`..playlist.sound_policy`).

* :func:`select_listening_pairs`: the pairs to label, spread over the distance range
  (``near`` / ``middle`` / ``far``: terciles of every candidate pair's distance) and over
  pairs of one video and of two videos, round-robin over those six strata, each song in
  as few pairs as possible. Deterministic for a seed and independent of input order;
  songs without stored audio are skipped. Like :mod:`.texture_listening_review`, the
  Studio shows the owner neither the distance nor the stratum.
* :class:`LabelStore`: ``data/listening-labels.json``, append-only (a changed answer is a
  new record; the latest one per pair counts), written atomically. Each record keeps the
  pair, the feature distance and per-block distances measured when the owner labelled
  it, and the extractor version, so a later extractor's fit can leave it out.
* :func:`label_summary_facts`: per-aspect agreement counts, for the song-prompt director
  to turn into rules of thumb.
"""

from __future__ import annotations

import hashlib
import json
import os
import statistics
import threading
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final

import numpy as np

from .listening_review import AXES
from .song_features import SongAudioFeatures, block_distances, distance_matrix

__all__ = [
    "ASPECTS", "ASPECT_LABELS", "BANDS", "DEFAULT_LABELS_PATH", "LABELS_FORMAT",
    "OVERALL_LABELS", "SCOPES", "LabelStore", "ListeningPair", "ListeningSong",
    "label_record", "label_summary_facts", "pair_id", "select_listening_pairs",
]

LABELS_FORMAT: Final[str] = "listening-labels-v1"
DEFAULT_LABELS_PATH: Final[Path] = Path("data/listening-labels.json")
OVERALL_LABELS: Final[tuple[str, ...]] = ("similar", "different")
ASPECT_LABELS: Final[tuple[str, ...]] = ("similar", "different", "unsure")
ASPECTS: Final[tuple[str, ...]] = AXES
BANDS: Final[tuple[str, ...]] = ("near", "middle", "far")
SCOPES: Final[tuple[str, ...]] = ("within_video", "cross_video")


@dataclass(frozen=True, slots=True)
class ListeningSong:
    """One stored song of an uploaded or ready video, with its measured features."""

    sha256: str
    song_id: str
    media_package_id: str
    video_title: str | None
    audio_uri: str | None
    """Where its WAV is stored (``None``: no audio to play, never offered)."""
    features: SongAudioFeatures


@dataclass(frozen=True, slots=True)
class ListeningPair:
    pair_id: str
    left: ListeningSong
    right: ListeningSong
    distance: float
    band: str
    scope: str


def pair_id(first_sha256: str, second_sha256: str) -> str:
    """A pair's stable id, the same in either order."""
    low, high = sorted((first_sha256, second_sha256))
    return "pair_" + hashlib.sha256(f"{low}|{high}".encode()).hexdigest()[:16]


def _order(seed: str, key: str) -> str:
    return hashlib.sha256(f"{seed}|{key}".encode()).hexdigest()


def select_listening_pairs(songs: Iterable[ListeningSong], *, count: int = 40,
                           seed: str = "phase3", exclude: Iterable[str] = ()
                           ) -> tuple[ListeningPair, ...]:
    """Up to ``count`` pairs to label, stratified (see the module docstring); pairs in
    ``exclude`` (already labelled) are not offered again."""
    if count < 0:
        raise ValueError("count must not be negative")
    unique: dict[str, ListeningSong] = {}
    for song in sorted(songs, key=lambda s: (s.sha256, s.media_package_id, s.song_id)):
        if song.audio_uri and song.sha256 not in unique:
            unique[song.sha256] = song
    usable = list(unique.values())
    if len(usable) < 2 or count == 0:
        return ()
    distances = distance_matrix([s.features for s in usable])
    skip = set(exclude)
    candidates: list[tuple[float, str, int, int]] = []
    for i in range(len(usable)):
        for j in range(i + 1, len(usable)):
            value = float(distances[i, j])
            pid = pair_id(usable[i].sha256, usable[j].sha256)
            if not np.isnan(value) and pid not in skip:
                candidates.append((value, pid, i, j))
    candidates.sort()
    strata: dict[tuple[str, str], list[tuple[str, float, str, int, int]]] = {
        (band, scope): [] for band in BANDS for scope in SCOPES}
    for rank, (value, pid, i, j) in enumerate(candidates):
        band = BANDS[min(2, rank * 3 // len(candidates))]
        scope = ("within_video" if usable[i].media_package_id == usable[j].media_package_id
                 else "cross_video")
        strata[(band, scope)].append((_order(seed, pid), value, pid, i, j))
    for members in strata.values():
        members.sort()
    usage: Counter[int] = Counter()
    taken: set[str] = set()
    chosen: list[ListeningPair] = []
    target = min(count, len(candidates))
    while len(chosen) < target:
        for (band, scope), members in strata.items():
            available = [m for m in members if m[2] not in taken]
            if not available:
                continue
            _, value, pid, i, j = min(available, key=lambda m: (usage[m[3]] + usage[m[4]],
                                                                m[0]))
            taken.add(pid)
            usage.update((i, j))
            chosen.append(ListeningPair(pair_id=pid, left=usable[i], right=usable[j],
                                        distance=value, band=band, scope=scope))
            if len(chosen) == target:
                break
    return tuple(chosen)


# --- labels -----------------------------------------------------------------------------

def label_record(pair: ListeningPair, overall: str, aspects: Mapping[str, str], *,
                 now: datetime, album_similarity: float | None = None,
                 labelled_by: str = "owner") -> dict[str, Any]:
    """One label as stored: the owner's answer and the measurements behind the pair now."""
    if overall not in OVERALL_LABELS:
        raise ValueError(f"overall must be one of {OVERALL_LABELS}")
    if set(aspects) != set(ASPECTS) or any(v not in ASPECT_LABELS for v in aspects.values()):
        raise ValueError(f"each aspect {ASPECTS} needs one of {ASPECT_LABELS}")
    blocks = block_distances(pair.left.features, pair.right.features)
    return {
        "pair_id": pair.pair_id,
        "left_sha256": pair.left.sha256, "right_sha256": pair.right.sha256,
        "left_song_id": pair.left.song_id, "right_song_id": pair.right.song_id,
        "left_media_package_id": pair.left.media_package_id,
        "right_media_package_id": pair.right.media_package_id,
        "scope": pair.scope, "band": pair.band,
        "distance": round(pair.distance, 6),
        "block_distances": {k: None if v is None else round(v, 6) for k, v in blocks.items()},
        "album_similarity": None if album_similarity is None else round(album_similarity, 6),
        "extractor_version": pair.left.features.extractor_version,
        "overall": overall,
        "aspects": {name: aspects[name] for name in ASPECTS},
        "labelled_at": now.isoformat(),
        "labelled_by": labelled_by,
    }


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock(path: Path) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(str(path.resolve()), threading.Lock())


class LabelStore:
    """``data/listening-labels.json``: ``{"format": ..., "records": [...]}``, append-only."""

    def __init__(self, path: Path = DEFAULT_LABELS_PATH) -> None:
        self.path = path

    def records(self) -> list[dict[str, Any]]:
        """Every record in the order given; an unreadable file raises, never reads empty."""
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"labels file {self.path} is not readable: {exc}") from exc
        if (not isinstance(data, dict) or data.get("format") != LABELS_FORMAT
                or not isinstance(data.get("records"), list)):
            raise ValueError(f"labels file {self.path} is not {LABELS_FORMAT}")
        return [r for r in data["records"] if isinstance(r, dict)]

    def latest(self) -> dict[str, dict[str, Any]]:
        """The latest record of each pair."""
        found: dict[str, dict[str, Any]] = {}
        for record in self.records():
            found[str(record.get("pair_id"))] = record
        return found

    def append(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """Add one record: the whole file is rewritten to a temporary file and moved over
        the old one, so a crash leaves either the old or the new file, never half."""
        with _lock(self.path):
            records = self.records()
            records.append(dict(record))
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
            temporary.write_text(json.dumps({"format": LABELS_FORMAT, "records": records},
                                            indent=1, sort_keys=True), encoding="utf-8")
            os.replace(temporary, self.path)
        return dict(record)


def _spread(values: Sequence[float]) -> dict[str, float] | None:
    if not values:
        return None
    return {"min": round(min(values), 4), "median": round(statistics.median(values), 4),
            "max": round(max(values), 4)}


def label_summary_facts(path: Path = DEFAULT_LABELS_PATH, *,
                        records: Iterable[Mapping[str, Any]] | None = None
                        ) -> dict[str, Any]:
    """Plain counts over the latest label of each pair, for Claude to read: how often
    each aspect agreed with the overall answer, and the measured distances of each class.
    Missing file: zero labels."""
    found: Iterable[Mapping[str, Any]] = (LabelStore(path).records() if records is None
                                          else records)
    latest = list({str(r.get("pair_id")): r for r in found}.values())
    overall = Counter(str(r.get("overall")) for r in latest)
    aspects: dict[str, dict[str, Any]] = {}
    for aspect in ASPECTS:
        answers = [(str((r.get("aspects") or {}).get(aspect)), str(r.get("overall")))
                   for r in latest]
        decided = [(a, o) for a, o in answers if a in OVERALL_LABELS]
        aspects[aspect] = {
            **{label: sum(a == label for a, _ in answers) for label in ASPECT_LABELS},
            "agrees_with_overall": (sum(a == o for a, o in decided) / len(decided)
                                    if decided else None),
            "similar_when_overall_different": sum(
                a == "similar" and o == "different" for a, o in answers),
            "different_when_overall_similar": sum(
                a == "different" and o == "similar" for a, o in answers),
        }
    distances = {label: _spread([float(r["distance"]) for r in latest
                                 if r.get("overall") == label
                                 and isinstance(r.get("distance"), int | float)])
                 for label in OVERALL_LABELS}
    return {
        "labels_format": LABELS_FORMAT,
        "labelled_pairs": len(latest),
        "overall": {label: overall.get(label, 0) for label in OVERALL_LABELS},
        "aspects": aspects,
        "distance_by_overall": distances,
        "by_scope": {scope: {label: sum(r.get("scope") == scope and r.get("overall") == label
                                        for r in latest) for label in OVERALL_LABELS}
                     for scope in SCOPES},
    }
