"""Channel memory (variety plan 2026-11-28 §1.1): one history of the brand's videos."""

from __future__ import annotations

from datetime import UTC, datetime
from io import BytesIO

import pytest
from PIL import Image
from plm_platform.channel_memory import (
    DEFAULT_WINDOWS,
    MemoryWindows,
    attach_notes,
    brand_for_directive,
    hash_distance,
    image_dhash,
    load_channel_memory,
    load_windows,
    recent_values,
)
from plm_platform.config import SettingsError

from tests.support.channel_memory_db import (
    create_memory_engine,
    insert_row,
    seed_in_flight,
    seed_upload,
)


def test_an_uploaded_video_carries_its_design_package_and_results() -> None:
    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1, subgenre="future_garage_focus", world="late_night_library",
                    motion="static_ambient", thumbnail_style="electric_city_night",
                    title_type="mood_context", concept="Future garage at a library desk",
                    titles=("Deep Work Music | Future Garage for Coding & Reading", "B"),
                    title="Edited published title", views=1234,
                    thumbnail=("s3://bucket/a.png", "c" * 64),
                    songs=[{"lead": "felt_piano", "texture": "night rain hush",
                            "energy_shape": "slow gentle build", "mood": "calm",
                            "scene": "night train window", "tempo": 88, "key": "F_minor"}])
        [row] = load_channel_memory(conn, brand_id="brand_a")
    assert row.state == "uploaded" and row.uploaded
    assert (row.youtube_video_id, row.media_package_id, row.workflow_id) == (
        "yt-1", "mp-1", "wf-1")
    assert (row.subgenre, row.visual_world, row.motion_profile) == (
        "future_garage_focus", "late_night_library", "static_ambient")
    assert (row.thumbnail_style, row.title_type) == ("electric_city_night", "mood_context")
    assert row.concept == "Future garage at a library desk"
    assert row.title == "Edited published title"
    assert row.titles[0].startswith("Deep Work Music")
    assert row.variation is not None and row.variation["published_title"] == row.title
    assert row.thumbnail == ("s3://bucket/a.png", "c" * 64)
    assert row.song_sha256s == ("a" * 64,)
    [song] = row.arrangement
    assert song.combo == ("felt_piano", "night rain hush", "slow gentle build")
    assert (song.mood, song.scene, song.tempo, song.key) == (
        "calm", "night train window", 88, "F_minor")
    assert row.results is not None
    assert (row.results.views, row.results.average_percentage_viewed) == (1234, 12.5)
    # Hooks for the per-song features and the performance table: not known yet.
    assert row.sound_fingerprint is None
    assert row.results.impressions is None and row.results.click_through_rate is None


def test_rows_are_the_brands_runs_in_flight_then_its_uploads_newest_first() -> None:
    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1, subgenre="minimal_pulse")
        seed_upload(conn, 2, subgenre="downtempo_synth")
        seed_upload(conn, 3, brand_id="brand_b", subgenre="organic_electronic")
        seed_in_flight(conn, 4, subgenre="ambient_breakbeat")
        seed_in_flight(conn, 5, state="CANCELLED", subgenre="deep_work_chillstep")
        seed_in_flight(conn, 6, state="FAILED", subgenre="deep_work_chillstep")
        seed_in_flight(conn, 7, subgenre="soft_cyber_electronica")
        rows = load_channel_memory(conn, brand_id="brand_a")
        uploads_only = load_channel_memory(conn, brand_id="brand_a", include_in_flight=False)
    assert [(r.state, r.subgenre) for r in rows] == [
        ("in_flight", "soft_cyber_electronica"), ("in_flight", "ambient_breakbeat"),
        ("uploaded", "downtempo_synth"), ("uploaded", "minimal_pulse")]
    assert recent_values(uploads_only, "subgenre") == ("downtempo_synth", "minimal_pulse")


def test_a_run_whose_video_is_up_is_counted_once_as_uploaded() -> None:
    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1, run_state="HELD")  # held after the upload (e.g. analysis)
        rows = load_channel_memory(conn, brand_id="brand_a")
    assert [r.state for r in rows] == ["uploaded"]


def test_a_run_not_designed_yet_has_the_sub_style_p2_named() -> None:
    directive = "6f1c7d1e-0000-4000-8000-000000000001"
    engine = create_memory_engine()
    with engine.begin() as conn:
        insert_row(conn, "ar", "ar_production_directive", id=directive,
                   brief_json={"subgenre": "organic_electronic"},
                   created_at=datetime(2026, 11, 2, tzinfo=UTC))
        seed_in_flight(conn, 1, designed=False, directive_id=directive)
        [row] = load_channel_memory(conn, brand_id="brand_a")
    assert (row.state, row.subgenre, row.experiment_id) == (
        "in_flight", "organic_electronic", None)


def test_a_rendered_run_in_flight_carries_its_package_titles() -> None:
    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_in_flight(conn, 1, world="snowy_cabin_desk", package_titles=("First", "Second"))
        [row] = load_channel_memory(conn, brand_id="brand_a")
    assert (row.media_package_id, row.title, row.titles) == ("mp-1", "First",
                                                             ("First", "Second"))
    assert row.visual_world == "snowy_cabin_desk"
    assert row.variation is not None and "published_title" not in row.variation


def test_as_of_and_genre_leave_rows_out() -> None:
    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1)
        seed_upload(conn, 2, genre="lofi")
        seed_upload(conn, 9)
        before = load_channel_memory(conn, brand_id="brand_a",
                                     as_of=datetime(2026, 11, 5, tzinfo=UTC))
        focus = load_channel_memory(conn, brand_id="brand_a", genre="focus_electronic")
    assert [r.media_package_id for r in before] == ["mp-2", "mp-1"]
    assert [r.media_package_id for r in focus] == ["mp-9", "mp-1"]


def test_a_database_without_the_other_schemas_has_no_memory() -> None:
    engine = create_memory_engine(schemas=("ar",))
    with engine.begin() as conn:
        assert load_channel_memory(conn, brand_id="brand_a") == ()
        assert brand_for_directive(conn, "dir-1") is None


def test_the_brand_of_a_directive_is_its_runs() -> None:
    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_in_flight(conn, 1, brand_id="brand_z")
        assert brand_for_directive(conn, "dir-1") == "brand_z"
        assert brand_for_directive(conn, "dir-unknown") is None


def test_notes_are_attached_by_run_or_package() -> None:
    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1)
        rows = load_channel_memory(conn, brand_id="brand_a")
    notes = [{"kind": "new_art", "text": "too dark", "media_package_id": "mp-1"},
             {"kind": "replace_song", "text": "drums too loud", "workflow_id": "wf-1"},
             {"kind": "other", "text": "elsewhere", "workflow_id": "wf-9"}]
    [row] = attach_notes(rows, notes)
    assert [n["text"] for n in row.notes] == ["too dark", "drums too loud"]


def test_windows_default_to_the_plan_and_are_settings() -> None:
    assert (DEFAULT_WINDOWS.subgenre, DEFAULT_WINDOWS.world, DEFAULT_WINDOWS.arrangement,
            DEFAULT_WINDOWS.titles, DEFAULT_WINDOWS.sound) == (3, 5, 8, 20, 10)
    assert load_windows({"PLM_MEMORY_WORLD_WINDOW": "4"}, dotenv_path="missing.env") == (
        MemoryWindows(world=4))
    with pytest.raises(SettingsError):
        load_windows({"PLM_MEMORY_TITLES_WINDOW": "many"}, dotenv_path="missing.env")
    with pytest.raises(SettingsError):
        MemoryWindows(subgenre=0)


def _png(draw: str) -> bytes:
    image = Image.new("RGB", (64, 36), "black")
    for x in range(64):
        for y in range(36):
            value = x * 4 if draw == "ramp" else (255 - x * 4 if draw == "reverse" else 128)
            image.putpixel((x, y), (value, value, value))
    out = BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def test_the_thumbnail_hash_finds_the_same_picture_and_tells_others_apart() -> None:
    ramp = image_dhash(_png("ramp"))
    assert hash_distance(ramp, image_dhash(_png("ramp"))) == 0
    assert hash_distance(ramp, image_dhash(_png("reverse"))) > 32
