"""``media.song_audio_features``: migration, idempotent store, P4 hook, history, backfill."""

from __future__ import annotations

import importlib.util
import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from media_factory.audio.song_features import EXTRACTOR_VERSION, measure_song_features
from media_factory.domain.models import MediaPackage, PlaylistSession, PlaylistTrack
from media_factory.storage.models import song_audio_features_table
from media_factory.storage.repositories import (
    insert_media_package,
    insert_playlist_session,
    insert_playlist_track,
)
from media_factory.storage.song_features import (
    backfill_song_features,
    get_song_features,
    load_past_video_songs,
    record_song_features,
    store_song_features,
)
from sqlalchemy.orm import Session, sessionmaker

from tests.support.media_audio import synth_track
from tests.support.media_backend import InMemoryArtifactStore
from tests.support.media_db import create_media_engine
from tests.support.seams import sample_lineage

ROOT = Path(__file__).resolve().parents[2]
REVISION = ROOT / "migrations/versions/media/media_0044c_song_audio_features.py"
NOW = datetime(2026, 11, 28, tzinfo=UTC)


def _revision() -> Any:
    spec = importlib.util.spec_from_file_location("media_0044c_test", REVISION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_migration_creates_only_the_features_table_and_drops_it_on_downgrade() -> None:
    script = _revision()
    assert script.revision == "0044c_song_audio_features"
    assert script.down_revision == "0043_youtube_localizations"
    for step, expected in (("upgrade", "CREATE TABLE media.song_audio_features"),
                           ("downgrade", "DROP TABLE media.song_audio_features")):
        output = io.StringIO()
        context = MigrationContext.configure(
            dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
        script.op = Operations(context)
        getattr(script, step)()
        sql = output.getvalue()
        assert expected in sql
        assert "PRIMARY KEY (sha256, extractor_version)" in sql or step == "downgrade"
        assert "ALTER TABLE" not in sql and "UPDATE " not in sql


@pytest.fixture
def engine() -> Iterator[sa.Engine]:
    engine = create_media_engine(static_pool=True)
    with engine.begin() as connection:
        connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS youtube")
        connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS music")
        connection.exec_driver_sql(
            "CREATE TABLE youtube.publication_records (media_package_id TEXT, "
            "published_at TIMESTAMP)")
        connection.exec_driver_sql(
            "CREATE TABLE music.audio_artifacts (object_uri TEXT, sha256 TEXT, "
            "artifact_type TEXT)")
    yield engine
    engine.dispose()


@pytest.fixture
def factory(engine: sa.Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine)


def _rows(session: Session) -> list[Any]:
    return list(session.execute(sa.select(song_audio_features_table)).all())


def test_a_recording_is_stored_once_per_extractor_version(
        factory: sessionmaker[Session]) -> None:
    features = measure_song_features(synth_track(seconds=3))
    with factory() as session:
        assert store_song_features(session, features, measured_by="test", now=NOW)
        assert not store_song_features(session, features, measured_by="test", now=NOW)
        session.commit()
        (row,) = _rows(session)
        assert row.sha256 == features.sha256 and row.extractor_version == EXTRACTOR_VERSION
        back = get_song_features(session, [features.sha256, "0" * 64])
        assert list(back) == [features.sha256]
        assert back[features.sha256].to_json() == json.loads(json.dumps(features.to_json()))


def test_the_import_hook_never_fails_the_import(factory: sessionmaker[Session],
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    audio = synth_track(seconds=3)
    with factory() as session:
        assert record_song_features(session, audio, now=NOW)
        assert not record_song_features(session, audio, now=NOW)  # idempotent
        session.commit()
        assert len(_rows(session)) == 1

    from media_factory.storage import song_features as module

    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("extractor bug")

    monkeypatch.setattr(module, "measure_song_features", broken)
    with factory() as session:
        assert not record_song_features(session, audio, now=NOW)


def test_a_database_failure_rolls_back_only_the_features_row(
        engine: sa.Engine) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE media.song_audio_features")
    with sessionmaker(bind=engine)() as session:
        session.execute(sa.text(
            "INSERT INTO music.audio_artifacts VALUES ('u', 's', 'full_mix')"))
        assert not record_song_features(session, synth_track(seconds=2), now=NOW)
        session.commit()
        assert session.execute(sa.text("SELECT count(*) FROM music.audio_artifacts")
                               ).scalar_one() == 1


def _published_video(session: Session, store: InMemoryArtifactStore, index: int,
                     audio: list[bytes], *, published: bool = True) -> MediaPackage:
    playlist = PlaylistSession.create(f"rel_{index}", f"exp_{index}", "arm", "brand_neon",
                                      180, now=NOW)
    insert_playlist_session(session, playlist)
    for position, data in enumerate(audio):
        stored = store.put_source(f"song_{index}_{position}", data)
        insert_playlist_track(session, PlaylistTrack.create(
            playlist.id, f"song_{index}_{position}", f"art_{index}_{position}", position,
            position * 60.0, (position + 1) * 60.0, title="t", audio_uri=stored.uri,
            audio_checksum=stored.sha256, now=NOW))
        record_song_features(session, data, now=NOW)
    package = MediaPackage.create(
        release_manifest_id=f"rel_{index}", experiment_id=f"exp_{index}",
        content_arm_id="arm", brand_id="brand_neon", playlist_session_id=playlist.id,
        visual_session_id="vis", video_master_uri="media://v", video_checksum="v",
        video_duration_seconds=180.0, render_profile="preview_360p_v1",
        audio_master_uri="media://a", audio_checksum="a", thumbnails=[], tracklist=[],
        chapters=[], metadata_candidates=[], short_source_assets=[],
        render_report={"variation": {"titles": [f"Video {index}"]}},
        lineage=sample_lineage(experiment_id=f"exp_{index}"), now=NOW)
    insert_media_package(session, package)
    if published:
        session.execute(sa.text(
            "INSERT INTO youtube.publication_records VALUES (:p, :t)"),
            {"p": package.media_package_id, "t": f"2026-11-0{1 + index}T00:00:00"})
    return package


def test_past_videos_are_the_uploaded_ones_newest_first_with_their_songs(
        factory: sessionmaker[Session]) -> None:
    store = InMemoryArtifactStore()
    with factory() as session:
        old = _published_video(session, store, 0, [synth_track(seconds=2, bpm=100.0)])
        new = _published_video(session, store, 1, [synth_track(seconds=2, bpm=130.0),
                                                   synth_track(seconds=2, tonic=5)])
        _published_video(session, store, 2, [synth_track(seconds=2, tonic=9)],
                         published=False)
        session.commit()
        videos = load_past_video_songs(session, "brand_neon")
        assert [v.media_package_id for v in videos] == [new.media_package_id,
                                                         old.media_package_id]
        assert videos[0].title == "Video 1"
        assert sorted(videos[0].songs) == ["song_1_0", "song_1_1"]
        assert videos[0].release_manifest_id == "rel_1"
        assert [v.media_package_id for v in load_past_video_songs(
            session, "brand_neon", window=1)] == [new.media_package_id]
        assert load_past_video_songs(session, "brand_other") == ()


def test_the_backfill_measures_each_stored_recording_once(
        factory: sessionmaker[Session]) -> None:
    store = InMemoryArtifactStore()
    first, second = synth_track(seconds=2, bpm=90.0), synth_track(seconds=2, bpm=140.0)
    a, b = store.put_source("a", first), store.put_source("b", second)
    with factory() as session:
        for uri, sha in ((a.uri, a.sha256), (b.uri, b.sha256), (b.uri, b.sha256),
                         ("media://missing/" + "9" * 64, "9" * 64)):
            session.execute(sa.text("INSERT INTO music.audio_artifacts VALUES "
                                    "(:u, :s, 'full_mix')"), {"u": uri, "s": sha})
        session.execute(sa.text("INSERT INTO music.audio_artifacts VALUES "
                                "('x', 'stem', 'stem_drums')"))
        session.commit()

    dry = backfill_song_features(factory, store, apply=False, now=lambda: NOW)
    assert dry.pending == 3 and dry.stored == [] and dry.refused == []
    with factory() as session:
        assert _rows(session) == []

    done = backfill_song_features(factory, store, apply=True, now=lambda: NOW)
    assert sorted(done.stored) == sorted([a.sha256, b.sha256])
    assert [sha for sha, _ in done.refused] == ["9" * 64]
    again = backfill_song_features(factory, store, apply=True, now=lambda: NOW)
    assert again.pending == 1 and again.stored == []
    with factory() as session:
        assert {row.measured_by for row in _rows(session)} == {"backfill"}


def test_the_backfill_command_dry_runs_by_default(factory: sessionmaker[Session],
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    from media_factory import cli
    from plm_platform.cli import app
    from typer.testing import CliRunner

    store = InMemoryArtifactStore()
    stored = store.put_source("a", synth_track(seconds=2))
    with factory() as session:
        session.execute(sa.text("INSERT INTO music.audio_artifacts VALUES "
                                "(:u, :s, 'full_mix')"), {"u": stored.uri, "s": stored.sha256})
        session.commit()
    monkeypatch.setattr(cli, "load_settings", lambda: None)
    monkeypatch.setattr(cli, "MinioArtifactStore", lambda _settings: store)
    monkeypatch.setattr(cli, "platform_session_factory", lambda: factory)

    dry = CliRunner().invoke(app, ["media", "backfill-song-features"])
    assert dry.exit_code == 0, dry.output
    assert "Recordings without features: 1" in dry.output and "Dry run" in dry.output
    with factory() as session:
        assert _rows(session) == []
    done = CliRunner().invoke(app, ["media", "backfill-song-features", "--apply"])
    assert done.exit_code == 0, done.output
    assert "Stored: 1" in done.output
    with factory() as session:
        assert len(_rows(session)) == 1
