"""Cross-video song and album checks on the full per-song features (variety plan 1.4)."""

from __future__ import annotations

import hashlib

import numpy as np
import pytest
from media_factory.audio.song_features import (
    EXTRACTOR_VERSION,
    SCALARS,
    VECTOR_SIZES,
    SongAudioFeatures,
)
from media_factory.playlist.sound_variance import (
    PastVideo,
    SongContrastPolicy,
    nearest_past_songs,
)

_SIGNED = {"mfcc_mean"}


def song(seed: int, *, like: SongAudioFeatures | None = None,
         noise: float = 0.02) -> SongAudioFeatures:
    """Random features (``seed``), or a slightly perturbed copy of ``like``."""
    rng = np.random.default_rng(seed)
    vectors: dict[str, tuple[float, ...] | None] = {}
    for name, size in VECTOR_SIZES.items():
        if like is not None:
            base = np.array(like.vectors[name]) + noise * rng.standard_normal(size)
        else:
            base = rng.standard_normal(size) if name in _SIGNED else rng.random(size)
        if name not in _SIGNED:
            base = np.abs(base)
        if name == "texture":
            parts = [base[i * 48:(i + 1) * 48] for i in range(4)]
            base = np.concatenate([p / np.linalg.norm(p) for p in parts])
        elif name not in ("mfcc_mean", "mfcc_std"):
            base = base / np.linalg.norm(base)
        vectors[name] = tuple(base.tolist())
    scalars = {name: (like.scalars[name] if like is not None else float(rng.uniform(0.1, 1)))
               for name in SCALARS}
    scalars["bpm"] = like.scalars["bpm"] if like is not None else float(rng.uniform(70, 140))
    return SongAudioFeatures(sha256=hashlib.sha256(f"{seed}".encode()).hexdigest(),
                             extractor_version=EXTRACTOR_VERSION, vectors=vectors,
                             scalars=scalars, camelot=None)


def video(index: int, songs: dict[str, SongAudioFeatures]) -> PastVideo:
    return PastVideo(media_package_id=f"mpkg_{index}", release_manifest_id=f"rel_{index}",
                     title=f"Video {index}", songs=songs)


def history(videos: int, per_video: int = 6) -> list[PastVideo]:
    return [video(v, {f"v{v}_s{s}": song(1000 * v + s) for s in range(per_video)})
            for v in range(videos)]


def test_with_little_history_a_near_copy_warns_on_the_fixed_fallback() -> None:
    past = history(1)
    copied = past[0].songs["v0_s2"]
    report = nearest_past_songs({"new_copy": song(7, like=copied), "new_fresh": song(8)},
                                past, current_release_manifest_id="rel_new")
    assert report["song_threshold_basis"] == "fixed_fallback"
    assert report["song_threshold"] == 0.95
    (warning,) = report["song_warnings"]
    assert warning["candidate_id"] == "new_copy"
    assert warning["nearest_candidate_id"] == "v0_s2"
    assert warning["nearest_media_package_id"] == "mpkg_0"
    assert warning["nearest_title"] == "Video 0"
    assert warning["similarity"] > 0.95
    fresh = next(s for s in report["songs"] if s["candidate_id"] == "new_fresh")
    assert not fresh["warn"]


def test_with_enough_history_the_threshold_is_the_channels_own_percentile() -> None:
    past = history(6)
    copied = past[3].songs["v3_s1"]
    report = nearest_past_songs({"new_copy": song(7, like=copied, noise=0.05),
                                 "new_fresh": song(8)},
                                past, current_release_manifest_id="rel_new")
    assert report["song_threshold_basis"] == "channel_percentile"
    assert report["song_reference_values"] == 36
    assert report["compared_videos"] == 6 and report["compared_songs"] == 36
    assert [w["candidate_id"] for w in report["song_warnings"]] == ["new_copy"]
    by_id = {s["candidate_id"]: s for s in report["songs"]}
    assert by_id["new_copy"]["percentile_rank"] == 100.0
    assert by_id["new_fresh"]["percentile_rank"] < 95.0
    # The threshold moves with the channel: a 50th-percentile policy warns more.
    looser = nearest_past_songs({"new_fresh": song(8)}, past,
                                current_release_manifest_id="rel_new",
                                policy=SongContrastPolicy(warn_percentile=0.0))
    assert looser["song_warnings"]


def test_an_album_made_of_a_past_videos_songs_warns_at_album_level() -> None:
    past = history(5)
    remake = {f"r{i}": song(50 + i, like=s, noise=0.05)
              for i, s in enumerate(past[2].songs.values())}
    report = nearest_past_songs(remake, past, current_release_manifest_id="rel_new")
    assert report["album_threshold_basis"] == "channel_percentile"
    assert report["album_reference_values"] == 5
    # Only the nearest past album can warn, as only the nearest song does.
    assert [a["media_package_id"] for a in report["album_warnings"]] == ["mpkg_2"]
    assert len(report["albums"]) == 5
    fresh = nearest_past_songs({f"f{i}": song(70 + i) for i in range(6)}, past,
                               current_release_manifest_id="rel_new")
    assert fresh["album_warnings"] == []


def test_the_same_release_and_videos_beyond_the_window_are_not_compared() -> None:
    past = history(4, per_video=2)
    same = video(9, {"mine": song(5)})
    same = PastVideo(media_package_id="mpkg_rerender", release_manifest_id="rel_new",
                     title=None, songs=same.songs)
    report = nearest_past_songs({"mine": song(5)}, [same, *past],
                                current_release_manifest_id="rel_new",
                                policy=SongContrastPolicy(window=2))
    assert report["compared_videos"] == 2
    assert {s["nearest_media_package_id"] for s in report["songs"]} <= {"mpkg_0", "mpkg_1"}


def test_no_history_compares_nothing_and_an_unmeasured_song_is_named() -> None:
    empty = nearest_past_songs({"a": song(1)}, [], current_release_manifest_id="r")
    assert empty["songs"] == [] and empty["unmeasured_current"] == []
    assert empty["compared_videos"] == 0
    blank = SongAudioFeatures(sha256="b" * 64, extractor_version=EXTRACTOR_VERSION,
                              vectors=dict.fromkeys(VECTOR_SIZES),
                              scalars=dict.fromkeys(SCALARS), camelot=None)
    report = nearest_past_songs({"blank": blank}, history(1),
                                current_release_manifest_id="r")
    assert report["unmeasured_current"] == ["blank"]


def test_the_render_report_carries_the_song_warning_for_the_studio() -> None:
    from media_factory.audio.song_features import measure_song_features

    from tests.support.media_audio import synth_track
    from tests.support.media_backend import InMemoryArtifactStore, StandInToolchain
    from tests.unit.test_media_rendering import _assemble

    store, toolchain = InMemoryArtifactStore(), StandInToolchain()
    # A past video that used the very first song's recording (as P4 stored it).
    reused = measure_song_features(synth_track(seconds=4.0, bpm=120.0, tonic=0))
    past = video(1, {"old_song": reused})
    result = _assemble(store, toolchain, song_history_loader=lambda: [past])
    contrast = result.media_package.render_report["album_texture"]["song_contrast"]
    assert contrast["coverage"] == "complete"
    assert contrast["compared_videos"] == 1
    (warning,) = contrast["song_warnings"]
    assert warning["candidate_id"] == "cand_0"
    assert warning["nearest_media_package_id"] == "mpkg_1"
    assert warning["similarity"] == pytest.approx(1.0)
    assert {s["candidate_id"] for s in contrast["songs"]} == {"cand_0", "cand_1", "cand_2"}
    # Sequencing saw the full features too.
    transitions = result.media_package.render_report["sequencing"]["transitions"]
    assert all("contrast" in t for t in transitions)

    unread = _assemble(InMemoryArtifactStore(), StandInToolchain(),
                       song_history_loader=lambda: None)
    report = unread.media_package.render_report["album_texture"]["song_contrast"]
    assert report["coverage"] == "unavailable" and report["song_warnings"] == []
    default = _assemble(InMemoryArtifactStore(), StandInToolchain())
    assert default.media_package.render_report["album_texture"]["song_contrast"][
        "coverage"] == "not_configured"


def test_the_same_recording_again_is_identical() -> None:
    past = history(1)
    report = nearest_past_songs({"again": past[0].songs["v0_s0"]}, past,
                                current_release_manifest_id="rel_new")
    assert report["song_warnings"][0]["similarity"] == pytest.approx(1.0)
