"""SQLite harness with every schema channel memory reads, and seeders for its rows.

``create_memory_engine`` attaches ``ar``, ``ops``, ``experiments``, ``media``,
``youtube`` and ``analytics`` and creates their tables; the ``seed_*`` helpers insert a
video (or a run in flight) with only the facts a test names, every other required column
filled with a placeholder.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from analytics.storage.models import ANALYTICS_METADATA
from autonomous_ar.storage.models import AR_METADATA
from experiments.storage.models import EXPERIMENTS_METADATA
from media_factory.storage.models import MEDIA_METADATA
from plm_platform.pipeline.store import PIPELINE_METADATA
from youtube_publishing.storage.models import YOUTUBE_METADATA

__all__ = ["SCHEMAS", "create_memory_engine", "insert_row", "seed_in_flight", "seed_upload"]

SCHEMAS = ("ar", "ops", "experiments", "media", "youtube", "analytics")
T0 = datetime(2026, 11, 1, tzinfo=UTC)


def create_memory_engine(*, schemas: Sequence[str] = SCHEMAS) -> sa.Engine:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", poolclass=sa.pool.StaticPool,
                              connect_args={"check_same_thread": False})
    with engine.begin() as connection:
        for schema in schemas:
            connection.exec_driver_sql(f"ATTACH DATABASE ':memory:' AS {schema}")
    metadata = {"ar": AR_METADATA, "ops": PIPELINE_METADATA,
                "experiments": EXPERIMENTS_METADATA, "media": MEDIA_METADATA,
                "youtube": YOUTUBE_METADATA, "analytics": ANALYTICS_METADATA}
    for schema in schemas:
        metadata[schema].create_all(engine)
    return engine


def _table(conn: sa.Connection, schema: str, name: str) -> sa.Table:
    for metadata in (AR_METADATA, PIPELINE_METADATA, EXPERIMENTS_METADATA, MEDIA_METADATA,
                     YOUTUBE_METADATA, ANALYTICS_METADATA):
        table = metadata.tables.get(f"{schema}.{name}")
        if table is not None:
            return table
    raise KeyError(f"{schema}.{name}")


def _placeholder(column: sa.Column[Any]) -> Any:
    kind = column.type
    if isinstance(kind, sa.DateTime):
        return T0
    if isinstance(kind, sa.Boolean):
        return False
    if isinstance(kind, (sa.Integer, sa.Float, sa.Numeric)):
        return 0
    if isinstance(kind, sa.JSON):
        return {}
    if isinstance(kind, sa.Uuid):
        return "00000000-0000-0000-0000-000000000000"
    return "{}" if column.name.endswith("_json") else "x"


def insert_row(conn: sa.Connection, schema: str, name: str, **values: Any) -> None:
    """Insert one row; required columns the caller does not name get a placeholder."""
    table = _table(conn, schema, name)
    row = dict(values)
    for column in table.columns:
        if column.name not in row and not column.nullable and column.default is None:
            row[column.name] = _placeholder(column)
    conn.execute(table.insert().values(**row))


def _design(conn: sa.Connection, experiment_id: str, directive_id: str, *, genre: str,
            subgenre: str | None, world: str | None, motion: str | None,
            thumbnail: str | None, title_type: str | None, concept: str | None,
            songs: Sequence[Mapping[str, Any]], created_at: datetime) -> None:
    fingerprint = f"fp-{experiment_id}"
    insert_row(conn, "experiments", "content_genomes", genome_id=f"g-{experiment_id}",
               fingerprint=fingerprint, genre=genre, subgenre=subgenre,
               dimensions_json=json.dumps({"visual_world": world}))
    insert_row(conn, "experiments", "experiments", experiment_id=experiment_id,
               production_directive_id=directive_id, base_genome_fingerprint=fingerprint,
               created_at=created_at, updated_at=created_at)
    package = f"pkg-{experiment_id}"
    insert_row(conn, "experiments", "content_packages", package_id=package,
               experiment_id=experiment_id, created_at=created_at)
    if world is not None:
        insert_row(conn, "experiments", "visual_specs", visual_spec_id=f"v-{experiment_id}",
                   package_id=package, experiment_id=experiment_id, visual_world=world,
                   motion_profile=motion or "slow_parallax")
    if thumbnail is not None:
        insert_row(conn, "experiments", "thumbnail_specs",
                   thumbnail_spec_id=f"t-{experiment_id}", package_id=package,
                   experiment_id=experiment_id, thumbnail_family=thumbnail)
    if title_type is not None or concept is not None:
        insert_row(conn, "experiments", "title_specs", title_spec_id=f"n-{experiment_id}",
                   package_id=package, experiment_id=experiment_id,
                   title_archetype=title_type or "activity_genre",
                   formatting_pattern=concept or "{mood} {genre} for {use_case}",
                   character_limit=70)
    for index, song in enumerate(songs):
        spec = {"creative_latitude": {"track_arrangement": {
            "lead_instrument": song.get("lead"), "texture": song.get("texture"),
            "energy_shape": song.get("energy_shape"), "track_mood": song.get("mood"),
            "scene": song.get("scene")}},
            "bounded_preferences": {"bpm": song.get("tempo", 90),
                                    "key_profile": song.get("key", "D_minor"),
                                    "mood": [song.get("mood") or "calm"]}}
        insert_row(conn, "experiments", "track_specs",
                   track_spec_id=f"trk-{experiment_id}-{index}", package_id=package,
                   experiment_id=experiment_id, spec_json=json.dumps(spec), spec_index=index)


def _package(conn: sa.Connection, package_id: str, experiment_id: str, *, brand_id: str,
             titles: Sequence[str], world: str | None, status: str, created_at: datetime,
             thumbnail: tuple[str, str] | None, variation: Mapping[str, Any] | None) -> None:
    fingerprint = (dict(variation) if variation is not None
                   else {"policy_version": "upload-variation-v1", "concept": titles[0]
                         if titles else "", "visual_world": world, "titles": list(titles),
                         "experiment_id": experiment_id})
    report = {"variation": fingerprint, "album_texture": {"evidence": {"track_signatures": [
        {"candidate_id": "c1", "artifact_sha256": "a" * 64, "signature": []}]}}}
    insert_row(conn, "media", "media_packages", id=package_id, media_package_id=package_id,
               release_manifest_id=f"rel-{package_id}", experiment_id=experiment_id,
               brand_id=brand_id, status=status, created_at=created_at,
               updated_at=created_at, render_report_json=json.dumps(report),
               metadata_candidates_json=json.dumps([{"title": t} for t in titles]),
               thumbnails_json=json.dumps(
                   [] if thumbnail is None
                   else [{"id": "A", "uri": thumbnail[0], "checksum": thumbnail[1]}]))


def seed_upload(conn: sa.Connection, n: int, *, brand_id: str = "brand_a",
                genre: str = "focus_electronic", subgenre: str | None = "minimal_pulse",
                world: str | None = "rainy_night_desk", motion: str | None = None,
                thumbnail_style: str | None = None, title_type: str | None = None,
                concept: str | None = None, titles: Sequence[str] = (),
                title: str | None = None, songs: Sequence[Mapping[str, Any]] = (),
                published_at: datetime | None = None, views: int | None = None,
                thumbnail: tuple[str, str] | None = None,
                variation: Mapping[str, Any] | None = None, run_state: str = "PUBLISHED",
                designed: bool = True) -> str:
    """Video ``n``: a run, P3's design, P6's package and P7's publication record.
    Returns the media package id."""
    at = published_at or T0.replace(day=1 + n)
    experiment, directive = f"exp-{n}", f"dir-{n}"
    insert_row(conn, "ops", "pipeline_runs", workflow_id=f"wf-{n}", directive_id=directive,
               brand_id=brand_id, state=run_state, last_sequence=1, created_at=at,
               updated_at=at)
    if designed:
        _design(conn, experiment, directive, genre=genre, subgenre=subgenre, world=world,
                motion=motion, thumbnail=thumbnail_style, title_type=title_type,
                concept=concept, songs=songs, created_at=at)
    titles = tuple(titles) or (f"Video {n} title one", f"Video {n} title two")
    package = f"mp-{n}"
    _package(conn, package, experiment, brand_id=brand_id, titles=titles, world=world,
             status="published", created_at=at, thumbnail=thumbnail, variation=variation)
    insert_row(conn, "youtube", "publication_records", publication_record_id=f"pub-{n}",
               youtube_video_id=f"yt-{n}", media_package_id=package,
               release_manifest_id=f"rel-{package}", experiment_id=experiment,
               production_directive_id=directive, title=title or titles[0],
               published_at=at, created_at=at, updated_at=at)
    if views is not None:
        insert_row(conn, "analytics", "video_metrics", id=f"vm-{n}", video_id=f"yt-{n}",
                   window="lifetime", date_str="2026-11-20", views=views,
                   average_view_duration_seconds=300.0, average_percentage_viewed=12.5,
                   status="valid", observed_at=at)
    return package


def seed_in_flight(conn: sa.Connection, n: int, *, brand_id: str = "brand_a",
                   state: str = "GENERATING", genre: str = "focus_electronic",
                   subgenre: str | None = "minimal_pulse", world: str | None = None,
                   motion: str | None = None, thumbnail_style: str | None = None,
                   title_type: str | None = None, designed: bool = True,
                   songs: Sequence[Mapping[str, Any]] = (),
                   package_titles: Sequence[str] = (), directive_id: str | None = None,
                   created_at: datetime | None = None) -> str:
    """Run ``n`` still being made (designed by P3 unless ``designed=False``; with
    ``package_titles``, P6 has rendered it). Returns the workflow id."""
    at = created_at or T0.replace(day=1 + n)
    experiment, directive = f"exp-{n}", directive_id or f"dir-{n}"
    insert_row(conn, "ops", "pipeline_runs", workflow_id=f"wf-{n}", directive_id=directive,
               brand_id=brand_id, state=state, last_sequence=1, created_at=at, updated_at=at)
    if designed:
        _design(conn, experiment, directive, genre=genre, subgenre=subgenre, world=world,
                motion=motion, thumbnail=thumbnail_style, title_type=title_type,
                concept=None, songs=songs, created_at=at)
    if package_titles:
        _package(conn, f"mp-{n}", experiment, brand_id=brand_id, titles=package_titles,
                 world=world, status="ready_for_publish", created_at=at, thumbnail=None,
                 variation=None)
    return f"wf-{n}"
