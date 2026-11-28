"""Per-song audio features (variety plan 1.3): one decode, sizes, unknowns, distances."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

import numpy as np
import pytest
from media_factory.audio import song_features as module
from media_factory.audio.contrast_probe import measure_contrast
from media_factory.audio.features import measure_features
from media_factory.audio.song_features import (
    EXTRACTOR_VERSION,
    SCALARS,
    VECTOR_SIZES,
    SongAudioFeatures,
    centroid,
    decode_pcm,
    distance_matrix,
    measure_song_features,
    song_distance,
    video_sound_fingerprint,
)

from tests.support.media_audio import synth_track


@pytest.fixture(scope="module")
def songs() -> dict[str, SongAudioFeatures]:
    specs: dict[str, dict[str, Any]] = {
        "a": {"bpm": 120.0, "tonic": 0},
        "a_near": {"bpm": 121.0, "tonic": 0, "amplitude": 0.2},
        "b": {"bpm": 90.0, "tonic": 7, "minor": True},
        "c": {"bpm": 140.0, "tonic": 3, "clicks": False},
    }
    return {name: measure_song_features(synth_track(seconds=12, **spec))
            for name, spec in specs.items()}


def test_every_feature_has_its_declared_size_and_the_key_and_tempo_are_measured(
        songs: dict[str, SongAudioFeatures]) -> None:
    song = songs["a"]
    assert song.extractor_version == EXTRACTOR_VERSION
    assert {name: len(v) for name, v in song.vectors.items() if v is not None} == dict(
        VECTOR_SIZES)
    assert set(song.scalars) == set(SCALARS)
    assert song.camelot == "8B"
    assert song.scalars["bpm"] == pytest.approx(120.0, abs=1.0)
    assert song.scalars["duration_seconds"] == pytest.approx(12.0)
    # A click on every beat at 120 BPM: about two onsets a second.
    assert song.scalars["onset_density"] == pytest.approx(2.0, abs=0.3)
    assert 0 < (song.scalars["spectral_centroid_mean"] or 0) < 1
    assert song.unknown == {}
    for name in ("rhythm", "pitch_motion", "energy_shape", "chroma"):
        assert math.hypot(*(song.vectors[name] or ())) == pytest.approx(1.0)


def test_the_contrast_vectors_are_the_probes_own() -> None:
    audio = synth_track(seconds=6, bpm=100.0, tonic=5)
    probe = measure_contrast(audio)
    song = measure_song_features(audio)
    assert song.sha256 == probe.sha256 == hashlib.sha256(audio).hexdigest()
    for probe_name, name in (("rhythm_onset_proxy", "rhythm"),
                             ("pitch_class_motion_proxy", "pitch_motion"),
                             ("energy_arc_proxy", "energy_shape")):
        assert song.vectors[name] == pytest.approx(probe.vectors[probe_name])


def test_a_decoded_recording_is_not_decoded_again(monkeypatch: pytest.MonkeyPatch) -> None:
    audio = synth_track(seconds=4)
    pcm = decode_pcm(audio)
    assert pcm is not None
    track = measure_features("x", b"", pcm=pcm)

    def no_decode(*_: object, **__: object) -> None:
        raise AssertionError("decoded twice")

    monkeypatch.setattr(module, "decode_pcm", no_decode)
    monkeypatch.setattr(module, "measure_features", no_decode)
    song = measure_song_features(b"", pcm=pcm, sha256="f" * 64, track=track)
    assert song.sha256 == "f" * 64
    assert song.vectors["texture"] == track.texture_signature


def test_undecodable_short_and_silent_audio_are_unknown_never_zero() -> None:
    broken = measure_song_features(b"not audio")
    assert broken.unknown == {"all": "undecodable"}
    assert all(v is None for v in broken.vectors.values())
    assert all(v is None for v in broken.scalars.values())
    short = measure_song_features(synth_track(seconds=0.5))
    assert short.unknown == {"all": "unsupported_length"}
    silent = measure_song_features(synth_track(seconds=3, amplitude=0.0))
    assert silent.vectors["rhythm"] is None and silent.unknown["rhythm"]
    assert silent.scalars["bpm"] is None and silent.unknown["bpm"] == "silent"
    assert song_distance(broken, silent) is None


def test_measuring_is_deterministic_and_round_trips_through_json() -> None:
    audio = synth_track(seconds=5, bpm=110.0, tonic=2, minor=True)
    first, second = measure_song_features(audio), measure_song_features(audio)
    assert first.to_json() == second.to_json()
    stored = json.loads(json.dumps(first.to_json()))
    back = SongAudioFeatures.from_json(first.sha256, EXTRACTOR_VERSION, stored)
    assert back.to_json() == first.to_json()
    assert len(json.dumps(stored)) < 12_000  # a few kB per song


def test_a_malformed_stored_vector_reads_back_unknown() -> None:
    song = SongAudioFeatures.from_json("a" * 64, EXTRACTOR_VERSION, {
        "vectors": {"rhythm": [1.0, 2.0], "chroma": ["x"] * 12},
        "scalars": {"bpm": True, "energy": float("nan"), "onset_density": 2},
    })
    assert song.vectors["rhythm"] is None and song.unknown["rhythm"] == "invalid_stored_vector"
    assert song.vectors["chroma"] is None
    assert song.scalars["bpm"] is None and song.scalars["energy"] is None
    assert song.scalars["onset_density"] == 2.0


def test_a_near_copy_is_far_closer_than_a_different_song(
        songs: dict[str, SongAudioFeatures]) -> None:
    near = song_distance(songs["a"], songs["a_near"])
    assert near is not None and near < 0.08
    for other in ("b", "c"):
        far = song_distance(songs["a"], songs[other])
        assert far is not None and far > 2 * near
    assert song_distance(songs["a"], songs["a"]) == 0.0


def test_the_distance_matrix_is_symmetric_and_bounded(
        songs: dict[str, SongAudioFeatures]) -> None:
    matrix = distance_matrix(list(songs.values()))
    assert np.allclose(matrix, matrix.T)
    assert np.all(np.diag(matrix) == 0.0)
    assert np.all((matrix >= 0) & (matrix <= 1))


def test_a_videos_fingerprint_is_mean_spread_and_similarity_matrix(
        songs: dict[str, SongAudioFeatures]) -> None:
    fingerprint = video_sound_fingerprint(songs)
    assert fingerprint["songs"] == sorted(songs)
    matrix = fingerprint["similarity"]
    assert len(matrix) == 4 and all(len(row) == 4 for row in matrix)
    assert all(matrix[i][i] == 1.0 for i in range(4))
    assert matrix[0][1] > matrix[0][2]  # a / a_near are the closest pair
    bpms = [s.scalars["bpm"] for s in songs.values() if s.scalars["bpm"] is not None]
    assert fingerprint["mean"]["bpm"] == pytest.approx(sum(bpms) / len(bpms), abs=1e-5)
    assert fingerprint["spread"]["bpm"] == pytest.approx(float(np.std(bpms)), abs=1e-5)
    assert len(fingerprint["mean"]["mfcc_mean"]) == 13
    assert len(fingerprint["spread"]["texture"]) == 192


def test_an_albums_centroid_is_comparable_with_its_songs(
        songs: dict[str, SongAudioFeatures]) -> None:
    middle = centroid([songs["a"], songs["a_near"]])
    assert math.hypot(*(middle.vectors["chroma"] or ())) == pytest.approx(1.0)
    distance = song_distance(middle, songs["a"])
    assert distance is not None and distance < (song_distance(middle, songs["b"]) or 1)
