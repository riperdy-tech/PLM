"""A project's songs uploaded as one playlist file, split at the gaps (owner 2026-12-04)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf  # type: ignore[import-untyped]
from plm_platform.dashboard.actions import ActionRefused
from plm_platform.dashboard.playlist import PlaylistError, find_cuts, split_playlist

from tests.unit.test_dashboard_studio import _studio

RATE = 8000


def _tone(seconds: float, freq: float) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    # a quiet passage inside the song (-40 dBFS) is not a gap between songs
    level = np.where((t > seconds / 2) & (t < seconds / 2 + 1.5), 0.01, 0.3)
    return (level * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _playlist(path: Path, songs: list[float], gap: float = 1.0) -> np.ndarray:
    silence = np.zeros(int(gap * RATE), dtype=np.float32)
    parts: list[np.ndarray] = []
    for n, seconds in enumerate(songs):
        if n:
            parts.append(silence)
        parts.append(_tone(seconds, 220.0 * (n + 1)))
    audio = np.concatenate(parts)
    sf.write(str(path), audio, RATE, subtype="PCM_16")
    return audio


def test_a_playlist_splits_into_its_songs_without_losing_a_sample(tmp_path: Path) -> None:
    source = tmp_path / "playlist.wav"
    _playlist(source, [40.0, 50.0, 45.0])
    original, _ = sf.read(str(source), dtype="int16")
    pieces = split_playlist(source, 3, tmp_path)
    assert [round(p.seconds) for p in pieces] == [40, 51, 46]  # each keeps half a gap
    joined = np.concatenate([sf.read(str(p.path), dtype="int16")[0] for p in pieces])
    assert np.array_equal(joined, original)
    assert all(sf.info(str(p.path)).subtype == "PCM_16" for p in pieces)


def test_too_few_gaps_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "playlist.wav"
    _playlist(source, [40.0, 40.0])
    with pytest.raises(PlaylistError, match="found 1 quiet gap"):
        split_playlist(source, 3, tmp_path)


def test_a_cut_that_leaves_a_tiny_song_is_refused() -> None:
    loud, quiet = 0.0, -90.0
    levels = [loud] * 100 + [quiet] * 20 + [loud] * 100 + [quiet] * 10 + [loud] * 2000
    with pytest.raises(PlaylistError, match="under 30 seconds"):
        find_cuts(levels, 3, window=400, rate=8000)


def test_the_studio_saves_every_song_of_a_playlist_or_none(tmp_path: Path) -> None:
    studio, _ = _studio(tmp_path, [{"case_id": "c1", "reason_code": "MANUAL_AUDIO_AWAITED"}])
    stems = ["trk_1-aaaa1111", "trk_1-bbbb2222"]
    source = tmp_path / "upload.wav"
    _playlist(source, [40.0, 45.0])
    with pytest.raises(ActionRefused, match="song_not_awaited"):
        studio.save_playlist(["trk_9-cccc3333"], source)
    with pytest.raises(ActionRefused, match="playlist_unsplittable"):
        studio.save_playlist(stems, _one_song(tmp_path))
    assert not (tmp_path / "music" / "trk_1-aaaa1111.wav").exists()
    saved = studio.save_playlist(stems, source)["saved"]
    assert [s["song"] for s in saved] == ["trk_1-aaaa1111.wav", "trk_1-bbbb2222.wav"]
    assert [round(s["seconds"]) for s in saved] == [40, 46]
    assert all((tmp_path / "music" / f"{stem}.wav").is_file() for stem in stems)


def _one_song(tmp_path: Path) -> Path:
    path = tmp_path / "one.wav"
    _playlist(path, [60.0])
    return path


def test_the_playlist_endpoint_streams_the_file_and_saves_the_songs(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from plm_platform.config import SERVICE_TOKEN_HEADER
    from plm_platform.dashboard import app as dashboard_app

    from tests.support.c1_api import SEAM_TOKEN
    from tests.unit.test_dashboard_studio import _client

    studio, _ = _studio(tmp_path, [{"case_id": "c1", "reason_code": "MANUAL_AUDIO_AWAITED"}])
    client = _client(studio)
    auth = {SERVICE_TOKEN_HEADER: SEAM_TOKEN}
    source = tmp_path / "upload.wav"
    _playlist(source, [40.0, 45.0])
    url = "/api/studio/playlist?stems=trk_1-aaaa1111,trk_1-bbbb2222"
    assert client.put(url, content=source.read_bytes()).status_code == 401
    answer = client.put(url, content=source.read_bytes(), headers=auth)
    assert answer.status_code == 200, answer.text
    assert [s["song"] for s in answer.json()["saved"]] == ["trk_1-aaaa1111.wav",
                                                          "trk_1-bbbb2222.wav"]
    monkeypatch.setattr(dashboard_app, "PLAYLIST_UPLOAD_LIMIT", 64)
    big = client.put(url, content=source.read_bytes(), headers=auth)
    assert big.status_code == 413
