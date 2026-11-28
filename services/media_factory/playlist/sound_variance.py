"""Warn when a new video sounds like one of the brand's last ones (owner 2026-11-09).

The catalog check (:mod:`.catalog`) refuses only near-identical recordings. Two videos
can share no recording and still sound alike, which viewers notice from one upload to
the next. This compares the album's average sound (the mean of its tracks' measured
four-part spectral signatures) with each of the brand's last
:attr:`SoundVariancePolicy.window` earlier albums, by cosine similarity.

The threshold comes from the brand's own catalog (measured 2026-11-09): the early lofi
and R&B albums the owner found too alike were 0.94-0.97 apart; the focus videos
"Working Late at the Observatory" and "Quiet Focus at Sunrise", which sound different,
0.88; albums of different genres 0.78-0.88.

It never blocks: the result rides in the render report and the Studio shows it at the
owner's review, because whether two videos are too alike is the owner's call.

**Richer fingerprint (variety plan 1.4, 2026-11-28).** :func:`nearest_past_songs` compares
each new song with every song of the brand's last :attr:`SongContrastPolicy.window`
*uploaded* videos on the full per-song features (:mod:`..audio.song_features`), and the
album's centroid with each past album's. Both warn against the channel's own history,
not a fixed number: a song warns when its nearest past song is closer than
:attr:`SongContrastPolicy.warn_percentile` of the past songs' own nearest-other-video
similarities (the like-for-like reference: a new song is also scored by its nearest
neighbour); an album when its nearest past album is closer than that percentile of the
past albums' own nearest-other-album similarities. With too little history the fixed
fallback applies. By construction about one song in a hundred warns at the 99th percentile
(each song is its own comparison); the album warning is one comparison per video. Still
warn-only: near-copies stay blocked by :mod:`.catalog` as before.

**Tuned (phase 3).** A sound policy fitted to the owner's listening labels
(:mod:`.sound_policy`) replaces the percentile, the fallbacks (song and album) and the
distance's block weights; the report names it (``tuning``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from ..audio.song_features import SongAudioFeatures, centroid, distance_matrix
from .catalog import CatalogAlbum

__all__ = [
    "DEFAULT_SONG_CONTRAST_POLICY", "DEFAULT_SOUND_VARIANCE_POLICY", "PastVideo",
    "SongContrastPolicy", "SoundVariancePolicy", "check_sound_variance",
    "nearest_past_songs", "reference_similarities",
]


@dataclass(frozen=True, slots=True)
class SoundVariancePolicy:
    version: str = "sound-variance-v1"
    window: int = 5
    too_similar: float = 0.94


DEFAULT_SOUND_VARIANCE_POLICY = SoundVariancePolicy()


def _signatures(tracks: object) -> list[list[float]]:
    found: list[list[float]] = []
    if not isinstance(tracks, list):
        return found
    for track in tracks:
        signature = track.get("signature") if isinstance(track, dict) else None
        if isinstance(signature, list | tuple) and signature and all(
                type(v) in (int, float) and math.isfinite(v) for v in signature):
            found.append([float(v) for v in signature])
    return found


def _mean(vectors: list[list[float]]) -> list[float] | None:
    if not vectors or len({len(v) for v in vectors}) != 1:
        return None
    return [sum(column) / len(vectors) for column in zip(*vectors, strict=True)]


def _cosine(a: list[float], b: list[float]) -> float | None:
    if len(a) != len(b):
        return None
    norm = math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))
    return None if norm == 0 else sum(x * y for x, y in zip(a, b, strict=True)) / norm


def check_sound_variance(current_tracks: object, *, current_release_manifest_id: str,
                         history: Sequence[CatalogAlbum],
                         policy: SoundVariancePolicy = DEFAULT_SOUND_VARIANCE_POLICY,
                         ) -> dict[str, Any]:
    """How alike this album sounds to each of the last earlier albums (newest first, as
    :func:`list_catalog_albums` loads them); ``too_similar`` names the ones at or above
    the policy's threshold. A re-render of the same release is not an earlier album; an
    album without usable signatures is counted, not compared."""
    report: dict[str, Any] = {"policy_version": policy.version,
                              "threshold": policy.too_similar, "compared": [],
                              "unmeasured_packages": 0, "too_similar": []}
    mine = _mean(_signatures(current_tracks))
    if mine is None:
        report["unmeasured_current"] = True
        return report
    earlier = [a for a in history if a.release_manifest_id != current_release_manifest_id]
    for album in earlier[:policy.window]:
        theirs = _mean(_signatures(album.track_signatures))
        similarity = None if theirs is None else _cosine(mine, theirs)
        if similarity is None:
            report["unmeasured_packages"] += 1
            continue
        titles = (album.variation or {}).get("titles") or []
        entry = {"media_package_id": album.media_package_id,
                 "title": str(titles[0]) if titles else None,
                 "similarity": round(similarity, 4)}
        report["compared"].append(entry)
        if similarity >= policy.too_similar:
            report["too_similar"].append(entry)
    return report


@dataclass(frozen=True, slots=True)
class SongContrastPolicy:
    """Declared, untuned thresholds of the song and album comparison (plan phase 3 fits
    them to the owner's labels)."""

    version: str = "song-contrast-v1"
    window: int = 10
    """Uploaded videos compared, newest first."""
    warn_percentile: float = 99.0
    """99th, not 95th: about one song in a hundred warns, so a normal ~15-song video
    usually shows none (plan 2026-11-28: no warning in normal runs)."""
    min_reference_videos: int = 3
    """Fewer past videos with measured songs than this: the fixed fallback applies."""
    min_reference_values: int = 20
    """Fewer reference song similarities than this: the fixed fallback applies."""
    fallback_similarity: float = 0.95
    """``1 - distance`` at or above which a song or album warns without enough history
    (synthetic near-copies measure about 0.955, different songs 0.64-0.83)."""
    album_warn_percentile: float | None = None
    """The album warning's percentile; ``None``: :attr:`warn_percentile`."""
    album_fallback_similarity: float | None = None
    """The album fallback; ``None``: :attr:`fallback_similarity`."""
    distance_weights: Mapping[str, float] | None = None
    """Block weights of the song distance; ``None``: the extractor's defaults."""
    tuning: str | None = None
    """The tuned sound policy these values come from (:mod:`.sound_policy`), if any."""


DEFAULT_SONG_CONTRAST_POLICY = SongContrastPolicy()


@dataclass(frozen=True, slots=True)
class PastVideo:
    """One uploaded video's songs and their measured features (by candidate id)."""

    media_package_id: str
    release_manifest_id: str
    title: str | None
    songs: Mapping[str, SongAudioFeatures]


def _threshold(reference: list[float], *, videos: int, minimum_values: int,
               policy: SongContrastPolicy, album: bool = False) -> tuple[float, str]:
    percentile, fallback = policy.warn_percentile, policy.fallback_similarity
    if album:
        if policy.album_warn_percentile is not None:
            percentile = policy.album_warn_percentile
        if policy.album_fallback_similarity is not None:
            fallback = policy.album_fallback_similarity
    if videos < policy.min_reference_videos or len(reference) < minimum_values:
        return fallback, "fixed_fallback"
    return float(np.percentile(reference, percentile)), "channel_percentile"


def _song_reference(similarity: np.ndarray[Any, Any], video_of: np.ndarray[Any, Any]
                    ) -> list[float]:
    """Every past song's nearest song in another past video (``similarity``: past x past)."""
    reference: list[float] = []
    for row, index in enumerate(video_of):
        others = similarity[row][video_of != index]
        others = others[~np.isnan(others)]
        if len(others):
            reference.append(float(others.max()))
    return reference


def _album_reference(similarity: np.ndarray[Any, Any]) -> list[float]:
    """Every past album's nearest other past album (``similarity``: past x past)."""
    reference: list[float] = []
    for i in range(len(similarity)):
        others = np.delete(similarity[i], i)
        others = others[~np.isnan(others)]
        if len(others):
            reference.append(float(others.max()))
    return reference


def reference_similarities(history: Sequence[PastVideo],
                           policy: SongContrastPolicy = DEFAULT_SONG_CONTRAST_POLICY,
                           ) -> tuple[list[float], list[float]]:
    """The channel's own distributions the warnings compare with (song, album), over the
    last :attr:`SongContrastPolicy.window` videos of ``history`` (newest first)."""
    past = [v for v in history if v.songs][:policy.window]
    songs = [video.songs[s] for video in past for s in sorted(video.songs)]
    video_of = np.array([i for i, video in enumerate(past) for _ in video.songs], dtype=int)
    song_similarity = 1.0 - distance_matrix(songs, weights=policy.distance_weights)
    centroids = [centroid([v.songs[s] for s in sorted(v.songs)]) for v in past]
    album_similarity = 1.0 - distance_matrix(centroids, weights=policy.distance_weights)
    return (_song_reference(song_similarity, video_of) if songs else [],
            _album_reference(album_similarity) if centroids else [])


def _rank(value: float, reference: list[float]) -> float | None:
    if not reference:
        return None
    return round(100.0 * sum(r < value for r in reference) / len(reference), 1)


def nearest_past_songs(current: Mapping[str, SongAudioFeatures],
                       history: Sequence[PastVideo], *, current_release_manifest_id: str,
                       policy: SongContrastPolicy = DEFAULT_SONG_CONTRAST_POLICY,
                       ) -> dict[str, Any]:
    """Each new song's nearest song in the last uploaded videos (``history`` newest
    first) and the album's similarity to each of them, with the warnings (see the module
    docstring). Similarity is ``1 - distance``; nothing here blocks."""
    past = [v for v in history if v.release_manifest_id != current_release_manifest_id
            and v.songs][:policy.window]
    owners = [(index, video, song_id) for index, video in enumerate(past)
              for song_id in sorted(video.songs)]
    current_ids = sorted(current)
    everything = ([current[i] for i in current_ids]
                  + [video.songs[song_id] for _, video, song_id in owners])
    similarity = 1.0 - distance_matrix(everything, weights=policy.distance_weights)
    first = len(current_ids)
    video_of = np.array([index for index, _, _ in owners], dtype=int)

    # Reference: every past song's nearest song in another past video.
    reference = _song_reference(similarity[first:, first:], video_of)
    song_threshold, song_basis = _threshold(
        reference, videos=len(past), minimum_values=policy.min_reference_values,
        policy=policy)

    songs: list[dict[str, Any]] = []
    unmeasured: list[str] = []
    for row, candidate_id in enumerate(current_ids):
        values = similarity[row, first:]
        if not len(values):
            continue
        if bool(np.all(np.isnan(values))):
            unmeasured.append(candidate_id)
            continue
        best = int(np.nanargmax(values))
        _, video, near_id = owners[best]
        value = float(values[best])
        songs.append({
            "candidate_id": candidate_id, "similarity": round(value, 4),
            "nearest_media_package_id": video.media_package_id,
            "nearest_title": video.title, "nearest_candidate_id": near_id,
            "percentile_rank": _rank(value, reference),
            "warn": value >= song_threshold,
        })

    # Albums: the centroid of each video's songs, against every past album.
    albums: list[dict[str, Any]] = []
    album_reference: list[float] = []
    album_threshold, album_basis = (
        policy.album_fallback_similarity if policy.album_fallback_similarity is not None
        else policy.fallback_similarity), "fixed_fallback"
    if current and past:
        centroids = [centroid([current[i] for i in current_ids])] + [
            centroid([v.songs[s] for s in sorted(v.songs)]) for v in past]
        album_similarity = 1.0 - distance_matrix(centroids, weights=policy.distance_weights)
        # Like the songs: each past album's nearest other past album.
        album_reference = _album_reference(album_similarity[1:, 1:])
        album_threshold, album_basis = _threshold(
            album_reference, videos=len(past), minimum_values=policy.min_reference_videos,
            policy=policy, album=True)
        mine = album_similarity[0, 1:]
        nearest = None if bool(np.all(np.isnan(mine))) else int(np.nanargmax(mine))
        for index, video in enumerate(past):
            value = float(mine[index])
            if math.isnan(value):
                continue
            albums.append({"media_package_id": video.media_package_id, "title": video.title,
                           "similarity": round(value, 4),
                           "percentile_rank": _rank(value, album_reference),
                           "warn": index == nearest and value >= album_threshold})
    return {
        "policy_version": policy.version,
        "tuning": policy.tuning,
        "window": policy.window,
        "warn_percentile": policy.warn_percentile,
        "compared_videos": len(past),
        "compared_songs": len(owners),
        "song_threshold": round(song_threshold, 4),
        "song_threshold_basis": song_basis,
        "song_reference_values": len(reference),
        "songs": songs,
        "song_warnings": [s for s in songs if s["warn"]],
        "album_threshold": round(album_threshold, 4),
        "album_threshold_basis": album_basis,
        "album_reference_values": len(album_reference),
        "albums": albums,
        "album_warnings": [a for a in albums if a["warn"]],
        "unmeasured_current": unmeasured,
    }
