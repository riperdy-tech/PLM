"""The Studio's listening page (variety plan phase 3): the owner labels song pairs.

``#studio/listen`` plays song A and song B of each pair (verified from the object store
by SHA-256) and takes the owner's answer: overall similar or different, and per aspect
(rhythm, melody, instruments, structure) similar, different or unsure. Answers go to
``data/listening-labels.json`` (``PLM_LISTENING_LABELS_FILE``) through
:class:`media_factory.audio.pair_listening.LabelStore`; ``plm media fit-sound-policy``
fits the sound thresholds to them.

The page never shows the measured distance or the pair's stratum (as the older P6
listening tools, so the numbers do not lead the ear). The pair is checked against the
songs on offer and its distance measured again on the server when the answer arrives.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from ..clock import Clock, SystemClock
from .actions import ActionRefused

if TYPE_CHECKING:
    from media_factory.audio.pair_listening import ListeningPair, ListeningSong

__all__ = ["LISTENING_TARGET", "ListeningReview", "build_listening"]

LISTENING_TARGET: Final[int] = 40
"""Pairs the owner is asked to label; the fit needs at least 30."""
_SEED: Final[str] = "phase3-v1"
_SONGS_TTL_SECONDS: Final[float] = 300.0


def _refuse(status: int, code: str, message: str) -> ActionRefused:
    return ActionRefused(status, code, message)


@dataclass
class ListeningReview:
    """Collaborators are injected (tests use in-memory songs and media)."""

    labels_file: Path
    load_songs: Callable[[], Sequence[ListeningSong]]
    """The measured songs of the brand's uploaded or ready videos."""
    media: Callable[[str, str], bytes]
    """Stored bytes by ``(uri, sha256)``, verified."""
    clock: Clock = field(default_factory=SystemClock)
    target: int = LISTENING_TARGET
    _cache: tuple[float, tuple[ListeningSong, ...]] | None = None
    _lock: Any = field(default_factory=threading.Lock)

    def _songs(self) -> tuple[ListeningSong, ...]:
        with self._lock:
            now = time.monotonic()
            if self._cache is None or now - self._cache[0] > _SONGS_TTL_SECONDS:
                self._cache = (now, tuple(self.load_songs()))
            return self._cache[1]

    def _store(self) -> Any:
        from media_factory.audio.pair_listening import LabelStore

        return LabelStore(self.labels_file)

    def _latest(self) -> dict[str, dict[str, Any]]:
        try:
            latest: dict[str, dict[str, Any]] = self._store().latest()
        except ValueError as exc:
            raise _refuse(409, "labels_unreadable", str(exc)) from exc
        return latest

    def _pairs(self, labelled: Mapping[str, Any]) -> tuple[ListeningPair, ...]:
        from media_factory.audio.pair_listening import select_listening_pairs

        wanted = max(self.target - len(labelled), 10)
        return select_listening_pairs(self._songs(), count=wanted, seed=_SEED,
                                      exclude=labelled)

    def queue(self) -> dict[str, Any]:
        """The pairs still to label (score-blind) and the progress."""
        from media_factory.audio.pair_listening import ASPECT_LABELS, ASPECTS, OVERALL_LABELS
        from media_factory.playlist.sound_policy import MIN_LABELS_TO_APPLY

        labelled = self._latest()
        pairs = self._pairs(labelled)
        overall = [str(r.get("overall")) for r in labelled.values()]
        return {
            "target": self.target,
            "labelled": len(labelled),
            "similar": overall.count("similar"),
            "different": overall.count("different"),
            "enough_to_fit": len(labelled) >= MIN_LABELS_TO_APPLY,
            "minimum_to_fit": MIN_LABELS_TO_APPLY,
            "labels_file": str(self.labels_file),
            "aspects": list(ASPECTS),
            "aspect_labels": list(ASPECT_LABELS),
            "overall_labels": list(OVERALL_LABELS),
            "pairs": [{"pair_id": p.pair_id, "a": p.left.sha256, "b": p.right.sha256}
                      for p in pairs],
        }

    def audio(self, sha256: str) -> bytes:
        """One offered song's WAV, verified against its SHA-256."""
        song = next((s for s in self._songs() if s.sha256 == sha256), None)
        if song is None or not song.audio_uri:
            raise _refuse(404, "song_unknown", f"{sha256!r} is not a song on offer")
        return self.media(song.audio_uri, song.sha256)

    def label(self, pair_id: str, a: str, b: str, overall: str,
              aspects: Mapping[str, str]) -> dict[str, Any]:
        """Store the owner's answer for one offered pair (a later answer supersedes)."""
        from media_factory.audio.pair_listening import (
            ListeningPair,
            label_record,
        )
        from media_factory.audio.pair_listening import (
            pair_id as make_pair_id,
        )
        from media_factory.audio.song_features import centroid, song_distance

        songs = {s.sha256: s for s in self._songs()}
        if a not in songs or b not in songs or a == b or make_pair_id(a, b) != pair_id:
            raise _refuse(404, "pair_unknown", f"{pair_id!r} is not a pair of songs on offer")
        left, right = songs[a], songs[b]
        distance = song_distance(left.features, right.features)
        if distance is None:
            raise _refuse(409, "pair_unmeasured", "the two songs share no measured feature")
        # The record keeps the stratum the pair was offered in (or labelled in before).
        latest = self._latest()
        offered = {p.pair_id: p for p in self._pairs(latest)}
        scope = ("within_video" if left.media_package_id == right.media_package_id
                 else "cross_video")
        band = str((latest.get(pair_id) or {}).get("band") or "unknown")
        pair = offered.get(pair_id) or ListeningPair(pair_id=pair_id, left=left, right=right,
                                                     distance=distance, band=band,
                                                     scope=scope)
        album_similarity = None
        if scope == "cross_video":
            videos = [[s.features for s in songs.values() if s.media_package_id == package]
                      for package in (left.media_package_id, right.media_package_id)]
            value = song_distance(centroid(videos[0], name="a"), centroid(videos[1], name="b"))
            album_similarity = None if value is None else 1.0 - value
        try:
            record = label_record(pair, overall, aspects, now=self.clock.now(),
                                  album_similarity=album_similarity)
            saved: dict[str, Any] = self._store().append(record)
        except ValueError as exc:
            raise _refuse(422, "label_invalid", str(exc)) from exc
        return {"saved": saved["pair_id"], "labelled": len(self._latest())}


def build_listening(platform: Any, *, env: Mapping[str, str] | None = None,
                    clock: Clock | None = None) -> ListeningReview:
    """Over the deployment: songs from the media tables, audio from the object store.
    ``platform=None``: no songs are offered (the page says so)."""
    process = os.environ if env is None else env
    labels = Path((process.get("PLM_LISTENING_LABELS_FILE") or "").strip()
                  or "data/listening-labels.json")
    brand = (process.get("PLM_STUDIO_BRAND_ID") or "").strip() or "longform_signal"
    engine: Any = None
    if platform is not None:
        from ..db import build_engine

        engine = build_engine(platform)

    def load_songs() -> Sequence[ListeningSong]:
        if engine is None:
            raise _refuse(503, "settings_unavailable", "the platform settings did not load")
        from media_factory.storage.listening_songs import load_listening_songs

        from ..db import session_factory

        with session_factory(engine)() as session:
            songs = load_listening_songs(session, brand)
            session.rollback()
        return songs

    def media(uri: str, sha256: str) -> bytes:
        if platform is None:
            raise _refuse(503, "settings_unavailable", "the platform settings did not load")
        from media_factory.artifacts import MinioArtifactStore
        from media_factory.errors import MediaAssemblyError, MediaInfrastructureError

        try:
            data: bytes = MinioArtifactStore(platform).fetch_verified(uri, sha256)
        except (MediaAssemblyError, MediaInfrastructureError) as exc:
            raise _refuse(410, "song_audio_unavailable", str(exc)) from exc
        return data

    return ListeningReview(labels_file=labels, load_songs=load_songs, media=media,
                           clock=clock or SystemClock())
