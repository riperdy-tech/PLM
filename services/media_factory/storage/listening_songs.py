"""The songs the owner may label in the Studio (variety plan phase 3).

The songs of the brand's latest videos that were uploaded (a YouTube publication record)
or are ready for it, newest first, with their stored features
(``media.song_audio_features``) and the audio URI the playlist stored, so the Studio can
play each one verified against its SHA-256. A song without a features row is left out;
one used in several videos is listed once (its newest video).
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..audio.pair_listening import ListeningSong
from ..audio.song_features import EXTRACTOR_VERSION
from ..domain.enums import PackageStatus
from .models import media_packages_table, playlist_tracks_table
from .song_features import _publication_records, _title, get_song_features

__all__ = ["load_listening_songs"]

_READY = (PackageStatus.READY_FOR_PUBLISH.value, PackageStatus.PUBLISHED.value)


def load_listening_songs(session: Session, brand_id: str, *, window: int = 20,
                         extractor_version: str = EXTRACTOR_VERSION,
                         ) -> tuple[ListeningSong, ...]:
    """The measured songs of the brand's last ``window`` uploaded or ready videos."""
    if not brand_id or window < 1:
        raise ValueError("brand_id and a positive window required")
    latest = (sa.select(_publication_records.c.media_package_id,
                        sa.func.max(_publication_records.c.published_at).label("published"))
              .group_by(_publication_records.c.media_package_id).subquery())
    packages = session.execute(
        sa.select(media_packages_table.c.media_package_id,
                  media_packages_table.c.playlist_session_id,
                  media_packages_table.c.render_report_json)
        .outerjoin(latest, latest.c.media_package_id == media_packages_table.c.media_package_id)
        .where(media_packages_table.c.brand_id == brand_id)
        .where(sa.or_(latest.c.published.is_not(None),
                      media_packages_table.c.status.in_(_READY)))
        .order_by(sa.func.coalesce(latest.c.published,
                                   media_packages_table.c.created_at).desc(),
                  media_packages_table.c.media_package_id)
        .limit(window)
    ).all()
    sessions = [row.playlist_session_id for row in packages]
    tracks = [] if not sessions else session.execute(
        sa.select(playlist_tracks_table.c.playlist_session_id, playlist_tracks_table.c.song_id,
                  playlist_tracks_table.c.audio_uri, playlist_tracks_table.c.audio_checksum)
        .where(playlist_tracks_table.c.playlist_session_id.in_(sessions))
        .order_by(playlist_tracks_table.c.playlist_session_id, playlist_tracks_table.c.position)
    ).all()
    stored = get_song_features(session, (t.audio_checksum for t in tracks),
                               extractor_version=extractor_version)
    by_session: dict[str, list[sa.Row[tuple[str, str, str, str]]]] = {}
    for track in tracks:
        by_session.setdefault(track.playlist_session_id, []).append(track)
    found: dict[str, ListeningSong] = {}
    for row in packages:
        try:
            title = _title(json.loads(row.render_report_json))
        except (TypeError, ValueError):
            title = None
        for track in by_session.get(row.playlist_session_id, []):
            features = stored.get(track.audio_checksum)
            if features is None or track.audio_checksum in found:
                continue
            found[track.audio_checksum] = ListeningSong(
                sha256=track.audio_checksum, song_id=track.song_id,
                media_package_id=row.media_package_id, video_title=title,
                audio_uri=track.audio_uri or None, features=features)
    return tuple(found.values())
