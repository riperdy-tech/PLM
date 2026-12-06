"""The song names the brand's videos already show (owner 2026-12-06).

A video that was uploaded (a YouTube publication record) or is ready for it shows its
songs' names in its chapters; :func:`..playlist.track_names.track_names` gives a new
video's songs names none of those videos used (a song shown before keeps its name).
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..domain.enums import PackageStatus
from .models import media_packages_table, playlist_tracks_table
from .song_features import _publication_records

__all__ = ["channel_track_names"]

logger = logging.getLogger(__name__)

_READY = (PackageStatus.READY_FOR_PUBLISH.value, PackageStatus.PUBLISHED.value)


def channel_track_names(session: Session, brand_id: str) -> dict[str, str]:
    """Name -> song id for every song the brand's uploaded or ready videos show (the
    oldest video's song when two songs shared a name). Empty (logged) when the history
    cannot be read: names then only differ within the video, as before. A savepoint
    keeps the caller's transaction usable."""
    published = sa.select(_publication_records.c.media_package_id).scalar_subquery()
    try:
        with session.begin_nested():
            rows = session.execute(
                sa.select(playlist_tracks_table.c.title, playlist_tracks_table.c.song_id)
                .join(media_packages_table, media_packages_table.c.playlist_session_id
                      == playlist_tracks_table.c.playlist_session_id)
                .where(media_packages_table.c.brand_id == brand_id)
                .where(sa.or_(media_packages_table.c.media_package_id.in_(published),
                              media_packages_table.c.status.in_(_READY)))
                .order_by(media_packages_table.c.created_at,
                          playlist_tracks_table.c.position)
            ).all()
    except SQLAlchemyError:
        logger.warning("song names of %s's videos not readable", brand_id, exc_info=True)
        return {}
    names: dict[str, str] = {}
    for title, song_id in rows:
        names.setdefault(title, song_id)
    return names
