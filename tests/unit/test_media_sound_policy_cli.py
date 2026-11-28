"""Phase 3 plumbing: the songs offered for listening, and ``plm media fit-sound-policy``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import sqlalchemy as sa
from media_factory.audio.pair_listening import LABELS_FORMAT
from media_factory.storage.listening_songs import load_listening_songs
from sqlalchemy.orm import Session, sessionmaker
from typer.testing import CliRunner

from tests.support.media_audio import synth_track
from tests.support.media_backend import InMemoryArtifactStore
from tests.unit.test_media_song_features_storage import (  # noqa: F401 - fixtures
    _published_video,
    engine,
    factory,
)
from tests.unit.test_media_sound_tuning import _records


def test_listening_songs_are_those_of_uploaded_or_ready_videos(
        factory: sessionmaker[Session]) -> None:  # noqa: F811 - the fixture
    store = InMemoryArtifactStore()
    shared = synth_track(seconds=2, bpm=100.0)
    with factory() as session:
        old = _published_video(session, store, 0, [shared, synth_track(seconds=2, tonic=7)])
        new = _published_video(session, store, 1, [synth_track(seconds=2, bpm=130.0),
                                                   shared])
        ready = _published_video(session, store, 2, [synth_track(seconds=2, tonic=9)],
                                 published=False)
        waiting = _published_video(session, store, 3, [synth_track(seconds=2, tonic=3)],
                                   published=False)
        session.execute(sa.text("UPDATE media.media_packages SET status = "
                                "'awaiting_thumbnail_art' WHERE media_package_id = :p"),
                        {"p": waiting.media_package_id})
        session.commit()
        songs = load_listening_songs(session, "brand_neon")
    packages = {s.media_package_id for s in songs}
    assert packages == {old.media_package_id, new.media_package_id, ready.media_package_id}
    assert len(songs) == 4  # the reused recording once, under its newest video
    reused = next(s for s in songs if s.song_id == "song_1_1")
    assert reused.media_package_id == new.media_package_id
    assert all(s.audio_uri and s.features.sha256 == s.sha256 for s in songs)
    assert next(s for s in songs if s.media_package_id == new.media_package_id
                ).video_title == "Video 1"


def _labels(path: Path, count: int) -> Path:
    path.write_text(json.dumps({"format": LABELS_FORMAT, "records": _records(count)}),
                    encoding="utf-8")
    return path


@pytest.fixture
def no_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    from media_factory import cli

    monkeypatch.setattr(cli, "_channel_reference", lambda _brand: None)


def test_the_fit_command_reports_and_writes_only_with_apply(
        tmp_path: Path, no_channel: None) -> None:
    from plm_platform.cli import app

    labels = _labels(tmp_path / "labels.json", 40)
    target = tmp_path / "policy" / "sound-policy.json"
    report = CliRunner().invoke(app, ["media", "fit-sound-policy", "--labels", str(labels),
                                      "--policy-file", str(target)])
    assert report.exit_code == 0, report.output
    assert "Labelled pairs: 40 (20 similar, 20 different)" in report.output
    assert "leave-one-out" in report.output and "untuned song warning" in report.output
    assert "Report only" in report.output and not target.exists()

    applied = CliRunner().invoke(app, ["media", "fit-sound-policy", "--labels", str(labels),
                                       "--policy-file", str(target), "--apply"])
    assert applied.exit_code == 0, applied.output
    written = json.loads(target.read_text(encoding="utf-8"))
    assert written["format"] == "sound-policy-v1" and written["version"] in applied.output
    again = CliRunner().invoke(app, ["media", "fit-sound-policy", "--labels", str(labels),
                                     "--policy-file", str(target), "--apply"])
    assert again.exit_code == 0
    assert json.loads(target.read_text(encoding="utf-8")) == written  # deterministic


def test_the_fit_command_refuses_to_apply_under_thirty_labels(
        tmp_path: Path, no_channel: None) -> None:
    from plm_platform.cli import app

    labels = _labels(tmp_path / "labels.json", 12)
    target = tmp_path / "sound-policy.json"
    refused = CliRunner().invoke(app, ["media", "fit-sound-policy", "--labels", str(labels),
                                       "--policy-file", str(target), "--apply"])
    assert refused.exit_code == 2
    assert "at least 30" in refused.output and not target.exists()
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    unreadable = CliRunner().invoke(app, ["media", "fit-sound-policy", "--labels",
                                          str(broken)])
    assert unreadable.exit_code == 2
