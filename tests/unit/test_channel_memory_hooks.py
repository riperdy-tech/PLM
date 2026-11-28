"""Channel memory reads the performance (plan §1.2) and sound (plan §1.3) tables."""

from __future__ import annotations

from datetime import UTC, datetime

from plm_platform.channel_memory import load_channel_memory

from tests.support.channel_memory_db import create_memory_engine, insert_row, seed_upload

AT = datetime(2026, 11, 20, tzinfo=UTC)


def test_reach_days_give_impressions_and_a_weighted_ctr() -> None:
    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1, views=100)
        for day, shown, ctr in (("2026-11-18", 1000, 0.04), ("2026-11-19", 3000, 0.02),
                                ("2026-11-20", 500, 0.01)):
            insert_row(conn, "analytics", "video_reach_daily", video_id="yt-1", date_str=day,
                       channel_id="UC1", impressions=shown, ctr_ratio=ctr,
                       source="youtube_reporting_reach", observed_at=AT)
        (video,) = load_channel_memory(conn, brand_id="brand_a", include_in_flight=False)
    assert video.results is not None
    assert video.results.impressions == 4500
    assert video.results.click_through_rate is not None
    assert abs(video.results.click_through_rate - (40 + 60 + 5) / 4500) < 1e-9


def test_stored_song_features_give_the_videos_sound_fingerprint() -> None:
    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1, views=10)
        insert_row(conn, "media", "song_audio_features", sha256="a" * 64,
                   extractor_version="song-features-v1",
                   features_json={"bpm": 90.0, "chroma": [0.5, 0.5], "key": "8A"},
                   measured_by="test", measured_at=AT)
        (video,) = load_channel_memory(conn, brand_id="brand_a", include_in_flight=False)
    assert video.sound_fingerprint is not None
    assert video.sound_fingerprint["measured"] == 1
    assert video.sound_fingerprint["mean"] == {"bpm": 90.0, "chroma": [0.5, 0.5]}
    assert video.sound_fingerprint["spread"] == {"bpm": 0.0}


def test_p6s_stored_feature_form_gives_the_fingerprint_too() -> None:
    """``media.song_audio_features.features_json`` is ``SongAudioFeatures.to_json()``:
    vectors and scalars apart (the director reads tempo, brightness... from the mean)."""
    from media_factory.audio.song_features import SongAudioFeatures

    stored = SongAudioFeatures(sha256="a" * 64, extractor_version="song-features-v1",
                               vectors={"chroma": (0.5,) * 12},
                               scalars={"bpm": 90.0, "spectral_centroid_mean": 0.2},
                               camelot="8A").to_json()
    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1, views=10)
        insert_row(conn, "media", "song_audio_features", sha256="a" * 64,
                   extractor_version="song-features-v1", features_json=stored,
                   measured_by="test", measured_at=AT)
        (video,) = load_channel_memory(conn, brand_id="brand_a", include_in_flight=False)
    assert video.sound_fingerprint is not None
    assert video.sound_fingerprint["mean"]["bpm"] == 90.0
    assert video.sound_fingerprint["mean"]["spectral_centroid_mean"] == 0.2
    assert video.sound_fingerprint["mean"]["chroma"] == [0.5] * 12


def test_without_the_tables_nothing_is_invented() -> None:
    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1, views=10)
        (video,) = load_channel_memory(conn, brand_id="brand_a", include_in_flight=False)
    assert video.results is not None and video.results.impressions is None
    assert video.sound_fingerprint is None
