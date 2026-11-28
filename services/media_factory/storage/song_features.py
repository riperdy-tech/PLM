"""``media.song_audio_features``: store, read and backfill per-song features (plan 1.3).

* :func:`record_song_features`: P4's import hook; measures the stored recording and writes
  its row inside a savepoint, and never fails the import.
* :func:`load_past_video_songs`: the songs of the brand's last uploaded videos (YouTube
  publication record -> P6 package -> its playlist tracks -> recording SHA-256 -> stored
  features), for :func:`media_factory.playlist.sound_variance.nearest_past_songs`. A
  stand-in until the channel-memory read model (plan 1.1) supplies the same history.
* :func:`backfill_song_features`: measure every stored P4 recording once from the
  artifact store (idempotent; dry run reads nothing and writes nothing).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..artifacts import ArtifactStore
from ..audio.song_features import (
    EXTRACTOR_VERSION,
    SongAudioFeatures,
    measure_song_features,
)
from ..errors import MediaAssemblyError, MediaInfrastructureError
from ..playlist.sound_variance import PastVideo
from .models import media_packages_table, playlist_tracks_table, song_audio_features_table

__all__ = [
    "BackfillSummary",
    "backfill_song_features",
    "get_song_features",
    "load_past_video_songs",
    "past_video_songs_or_none",
    "record_song_features",
    "store_song_features",
]

logger = logging.getLogger(__name__)

# Read-only views of the other phases' tables this module joins (P7's publication
# record, P4's audio artifacts); their owners define them, nothing here writes them.
_publication_records = sa.table(
    "publication_records",
    sa.column("media_package_id", sa.String),
    sa.column("published_at", sa.DateTime(timezone=True)),
    schema="youtube",
)
_audio_artifacts = sa.table(
    "audio_artifacts",
    sa.column("object_uri", sa.String),
    sa.column("sha256", sa.String),
    sa.column("artifact_type", sa.String),
    schema="music",
)


def store_song_features(session: Session, features: SongAudioFeatures, *,
                        measured_by: str, now: datetime) -> bool:
    """Insert the row unless one exists for this recording and version; ``True`` if new."""
    exists = session.execute(
        sa.select(song_audio_features_table.c.sha256)
        .where(song_audio_features_table.c.sha256 == features.sha256)
        .where(song_audio_features_table.c.extractor_version == features.extractor_version)
    ).first()
    if exists is not None:
        return False
    session.execute(song_audio_features_table.insert().values(
        sha256=features.sha256, extractor_version=features.extractor_version,
        features_json=features.to_json(), measured_by=measured_by, measured_at=now))
    return True


def get_song_features(session: Session, sha256s: Iterable[str], *,
                      extractor_version: str = EXTRACTOR_VERSION,
                      ) -> dict[str, SongAudioFeatures]:
    """Stored features of these recordings (current version), by SHA-256."""
    wanted = sorted(set(sha256s))
    if not wanted:
        return {}
    rows = session.execute(
        sa.select(song_audio_features_table.c.sha256, song_audio_features_table.c.features_json)
        .where(song_audio_features_table.c.sha256.in_(wanted))
        .where(song_audio_features_table.c.extractor_version == extractor_version)
    ).all()
    found: dict[str, SongAudioFeatures] = {}
    for sha256, stored in rows:
        data = json.loads(stored) if isinstance(stored, str) else stored
        if isinstance(data, dict):
            found[sha256] = SongAudioFeatures.from_json(sha256, extractor_version, data)
    return found


def record_song_features(session: Session, audio: bytes, *, now: datetime,
                         measured_by: str = "p4_import") -> bool:
    """P4's hook after a song's artifact is stored: measure it and keep the row.

    Never raises: a measurement or database failure is logged and rolled back to a
    savepoint, so the import (and its transaction) goes on; the backfill fills the gap.
    """
    try:
        features = measure_song_features(audio)
    except Exception:  # a feature failure must never fail an import
        logger.warning("song features not measured", exc_info=True)
        return False
    try:
        with session.begin_nested():
            return store_song_features(session, features, measured_by=measured_by, now=now)
    except SQLAlchemyError:
        logger.warning("song features for %s not stored", features.sha256, exc_info=True)
        return False


def _title(report: object) -> str | None:
    variation = report.get("variation") if isinstance(report, dict) else None
    titles = variation.get("titles") if isinstance(variation, dict) else None
    return str(titles[0]) if isinstance(titles, list) and titles else None


def load_past_video_songs(session: Session, brand_id: str, *, window: int = 10,
                          extractor_version: str = EXTRACTOR_VERSION,
                          ) -> tuple[PastVideo, ...]:
    """The brand's last ``window`` uploaded videos (newest first) with their songs'
    stored features; a song with no stored row is left out of its video."""
    if not brand_id or window < 1:
        raise ValueError("brand_id and a positive window required")
    latest = (sa.select(_publication_records.c.media_package_id,
                        sa.func.max(_publication_records.c.published_at).label("published"))
              .group_by(_publication_records.c.media_package_id).subquery())
    packages = session.execute(
        sa.select(media_packages_table.c.media_package_id,
                  media_packages_table.c.release_manifest_id,
                  media_packages_table.c.playlist_session_id,
                  media_packages_table.c.render_report_json)
        .join(latest, latest.c.media_package_id == media_packages_table.c.media_package_id)
        .where(media_packages_table.c.brand_id == brand_id)
        .order_by(latest.c.published.desc(), media_packages_table.c.media_package_id)
        .limit(window)
    ).all()
    tracks: dict[str, list[tuple[str, str]]] = {}
    sessions = [row.playlist_session_id for row in packages]
    if sessions:
        for row in session.execute(
            sa.select(playlist_tracks_table.c.playlist_session_id,
                      playlist_tracks_table.c.song_id, playlist_tracks_table.c.audio_checksum)
            .where(playlist_tracks_table.c.playlist_session_id.in_(sessions))
            .order_by(playlist_tracks_table.c.playlist_session_id,
                      playlist_tracks_table.c.position)
        ).all():
            tracks.setdefault(row.playlist_session_id, []).append(
                (row.song_id, row.audio_checksum))
    stored = get_song_features(
        session, (sha for songs in tracks.values() for _, sha in songs),
        extractor_version=extractor_version)
    videos: list[PastVideo] = []
    for row in packages:
        try:
            report: Any = json.loads(row.render_report_json)
        except (TypeError, ValueError):
            report = None
        videos.append(PastVideo(
            media_package_id=row.media_package_id,
            release_manifest_id=row.release_manifest_id,
            title=_title(report),
            songs={song_id: stored[sha] for song_id, sha in tracks.get(
                row.playlist_session_id, []) if sha in stored}))
    return tuple(videos)


def past_video_songs_or_none(session: Session, brand_id: str, *, window: int = 10,
                             ) -> tuple[PastVideo, ...] | None:
    """:func:`load_past_video_songs`, or ``None`` (logged) when the history cannot be
    read, e.g. before the migration: the warning is advice and must not stop a render.
    A savepoint keeps the caller's transaction usable."""
    try:
        with session.begin_nested():
            return load_past_video_songs(session, brand_id, window=window)
    except SQLAlchemyError:
        logger.warning("song history for %s not readable", brand_id, exc_info=True)
        return None


@dataclass
class BackfillSummary:
    """What a backfill did (or, in a dry run, would do)."""

    pending: int = 0
    """Stored recordings with no row for the current extractor version."""
    stored: list[str] = field(default_factory=list)
    refused: list[tuple[str, str]] = field(default_factory=list)


def backfill_song_features(
    session_factory: Callable[[], Session], store: ArtifactStore, *, apply: bool,
    now: Callable[[], datetime], limit: int | None = None,
) -> BackfillSummary:
    """Measure every stored P4 recording that has no row yet, one transaction each.

    Without ``apply`` it only counts what is pending: no audio is read, nothing written.
    Each recording is fetched verified against its SHA-256; a refusal is reported and
    the run goes on. Running it again measures only what is still missing."""
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")
    with session_factory() as session:
        done = sa.select(song_audio_features_table.c.sha256).where(
            song_audio_features_table.c.extractor_version == EXTRACTOR_VERSION)
        pending: Sequence[Any] = session.execute(
            sa.select(_audio_artifacts.c.sha256, sa.func.min(_audio_artifacts.c.object_uri))
            .where(_audio_artifacts.c.artifact_type == "full_mix")
            .where(_audio_artifacts.c.sha256.not_in(done))
            .group_by(_audio_artifacts.c.sha256)
            .order_by(_audio_artifacts.c.sha256)
        ).all()
        session.rollback()
    summary = BackfillSummary(pending=len(pending))
    if not apply:
        return summary
    for sha256, uri in pending[:limit]:
        try:
            audio = store.fetch_verified(uri, sha256)
        except (MediaAssemblyError, MediaInfrastructureError) as exc:
            summary.refused.append((sha256, getattr(exc, "code", type(exc).__name__)))
            continue
        features = measure_song_features(audio, sha256=sha256)
        with session_factory() as session:
            try:
                if store_song_features(session, features, measured_by="backfill", now=now()):
                    summary.stored.append(sha256)
                session.commit()
            except SQLAlchemyError as exc:
                session.rollback()
                summary.refused.append((sha256, type(exc).__name__))
    return summary
