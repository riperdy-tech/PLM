"""Variety plan phase 3: listening pairs, the owner's labels, the fit and the tuned policy."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from media_factory.audio.pair_listening import (
    ASPECTS,
    LabelStore,
    ListeningSong,
    label_record,
    label_summary_facts,
    pair_id,
    select_listening_pairs,
)
from media_factory.audio.song_features import (
    DISTANCE_WEIGHTS,
    EXTRACTOR_VERSION,
    block_distances,
    distance_matrix,
    song_distance,
)
from media_factory.playlist.sequencer import (
    DEFAULT_SEQUENCING_POLICY,
    sequence_tracks,
)
from media_factory.playlist.sound_policy import (
    MIN_LABELS_TO_APPLY,
    combined_distance,
    fit_sound_policy,
    load_sound_policy,
    youden_threshold,
)
from media_factory.playlist.sound_variance import (
    DEFAULT_SONG_CONTRAST_POLICY,
    nearest_past_songs,
    reference_similarities,
)
from plm_contracts.seams.c3 import DurationRangeSeconds

from tests.unit.test_media_sequencer_contrast import _adjacent, _pool, _with
from tests.unit.test_media_song_contrast import history, song

NOW = datetime(2026, 11, 29, 12, tzinfo=UTC)


def _songs(videos: int = 4, per_video: int = 5, *, copies: bool = True) -> list[ListeningSong]:
    found: list[ListeningSong] = []
    for v in range(videos):
        for s in range(per_video):
            base = song(100 * v + s)
            if copies and s == 1:  # a near-copy of the video's first song: a "near" pair
                base = song(100 * v + s + 50, like=found[-1].features)
            found.append(ListeningSong(
                sha256=base.sha256, song_id=f"v{v}_s{s}", media_package_id=f"mpkg_{v}",
                video_title=f"Video {v}", audio_uri=f"media://songs/{base.sha256}",
                features=base))
    return found


# --- block distances ---------------------------------------------------------------------

def test_the_block_distances_combine_into_the_song_distance() -> None:
    a, b = song(1), song(2)
    blocks = block_distances(a, b)
    assert set(blocks) == set(DISTANCE_WEIGHTS)
    assert combined_distance(blocks, DISTANCE_WEIGHTS) == pytest.approx(song_distance(a, b))
    heavy = {**DISTANCE_WEIGHTS, "tempo": 5.0}
    assert float(distance_matrix([a, b], weights=heavy)[0, 1]) == pytest.approx(
        combined_distance(blocks, heavy))


# --- pair selection ----------------------------------------------------------------------

def test_pairs_are_stratified_by_distance_and_scope() -> None:
    pairs = select_listening_pairs(_songs(), count=24, seed="s1")
    assert len(pairs) == 24
    assert len({p.pair_id for p in pairs}) == 24
    strata = Counter((p.band, p.scope) for p in pairs)
    assert {band for band, _ in strata} == {"near", "middle", "far"}
    assert {scope for _, scope in strata} == {"within_video", "cross_video"}
    near = [p.distance for p in pairs if p.band == "near"]
    far = [p.distance for p in pairs if p.band == "far"]
    assert max(near) < min(far)
    # Song use is spread: no song plays in more than a few pairs.
    usage = Counter(sha for p in pairs for sha in (p.left.sha256, p.right.sha256))
    assert max(usage.values()) <= 3


def test_pair_selection_is_deterministic_and_order_independent() -> None:
    songs = _songs()
    first = select_listening_pairs(songs, count=20, seed="s1")
    again = select_listening_pairs(list(reversed(songs)), count=20, seed="s1")
    assert [p.pair_id for p in first] == [p.pair_id for p in again]
    other = select_listening_pairs(songs, count=20, seed="s2")
    assert [p.pair_id for p in other] != [p.pair_id for p in first]


def test_pairs_without_audio_or_already_labelled_are_skipped() -> None:
    songs = _songs(videos=2, per_video=3)
    silent = songs[0]
    songs[0] = replace(silent, audio_uri=None)
    pairs = select_listening_pairs(songs, count=40, seed="s")
    assert all(silent.sha256 not in (p.left.sha256, p.right.sha256) for p in pairs)
    assert len(pairs) == 10  # 5 songs with audio: every pair
    done = {pairs[0].pair_id}
    rest = select_listening_pairs(songs, count=40, seed="s", exclude=done)
    assert len(rest) == 9 and pairs[0].pair_id not in {p.pair_id for p in rest}
    assert pair_id(songs[1].sha256, songs[2].sha256) == pair_id(songs[2].sha256,
                                                                songs[1].sha256)


# --- labels ------------------------------------------------------------------------------

def _aspects(value: str = "similar") -> dict[str, str]:
    return dict.fromkeys(ASPECTS, value)


def test_labels_are_appended_atomically_and_the_latest_counts(tmp_path: Path) -> None:
    store = LabelStore(tmp_path / "labels.json")
    assert store.records() == [] and store.latest() == {}
    (pair, *_) = select_listening_pairs(_songs(), count=3, seed="s")
    first = store.append(label_record(pair, "similar", _aspects(), now=NOW))
    assert first["distance"] == round(pair.distance, 6)
    assert first["extractor_version"] == EXTRACTOR_VERSION
    assert first["labelled_at"] == NOW.isoformat()
    assert set(first["block_distances"]) == set(DISTANCE_WEIGHTS)
    store.append(label_record(pair, "different", _aspects("unsure"), now=NOW))
    assert len(store.records()) == 2  # append-only: the first answer is kept
    assert store.latest()[pair.pair_id]["overall"] == "different"
    saved = json.loads((tmp_path / "labels.json").read_text(encoding="utf-8"))
    assert saved["format"] == "listening-labels-v1" and len(saved["records"]) == 2
    assert not list(tmp_path.glob("*.tmp"))


def test_invalid_labels_and_a_corrupt_file_are_refused(tmp_path: Path) -> None:
    (pair, *_) = select_listening_pairs(_songs(), count=1, seed="s")
    with pytest.raises(ValueError, match="overall"):
        label_record(pair, "maybe", _aspects(), now=NOW)
    with pytest.raises(ValueError, match="aspect"):
        label_record(pair, "similar", {"rhythm": "similar"}, now=NOW)
    path = tmp_path / "labels.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="labels file"):
        LabelStore(path).append(label_record(pair, "similar", _aspects(), now=NOW))
    assert path.read_text(encoding="utf-8") == "{not json"  # never overwritten


def test_label_summary_facts_give_per_aspect_agreement(tmp_path: Path) -> None:
    store = LabelStore(tmp_path / "labels.json")
    pairs = select_listening_pairs(_songs(), count=4, seed="s")
    store.append(label_record(pairs[0], "similar", _aspects(), now=NOW))
    store.append(label_record(pairs[1], "similar", {**_aspects(), "melody": "different"},
                              now=NOW))
    store.append(label_record(pairs[2], "different", {**_aspects("different"),
                                                      "rhythm": "similar"}, now=NOW))
    store.append(label_record(pairs[3], "different", _aspects("unsure"), now=NOW))
    facts = label_summary_facts(tmp_path / "labels.json")
    assert facts["labelled_pairs"] == 4
    assert facts["overall"] == {"similar": 2, "different": 2}
    melody = facts["aspects"]["melody"]
    assert melody["similar"] == 1 and melody["different"] == 2 and melody["unsure"] == 1
    assert melody["agrees_with_overall"] == pytest.approx(2 / 3)
    assert facts["aspects"]["rhythm"]["similar_when_overall_different"] == 1
    assert label_summary_facts(tmp_path / "missing.json")["labelled_pairs"] == 0


# --- the fit -----------------------------------------------------------------------------

def test_youden_finds_the_gap_of_separable_data() -> None:
    values = [0.03, 0.05, 0.07, 0.20, 0.25, 0.30]
    fit = youden_threshold(values, [True, True, True, False, False, False],
                           positive_below=True)
    assert fit.threshold == pytest.approx(0.135)
    assert fit.balanced_accuracy == 1.0
    above = youden_threshold([0.9, 0.95, 0.5, 0.6], [True, True, False, False],
                             positive_below=False)
    assert above.threshold == pytest.approx(0.75) and above.balanced_accuracy == 1.0


def _records(n: int, *, gap: tuple[float, float] = (0.08, 0.14)) -> list[dict[str, Any]]:
    """``n`` labels: similar below the gap, different above, two videos per pair."""
    rng = np.random.default_rng(3)
    records = []
    for i in range(n):
        similar = i % 2 == 0
        distance = (rng.uniform(0.01, gap[0]) if similar else rng.uniform(gap[1], 0.4))
        blocks = dict.fromkeys(DISTANCE_WEIGHTS, float(distance))
        records.append({
            "pair_id": f"pair_{i:04d}", "left_sha256": f"{i:064x}",
            "right_sha256": f"{i + 10_000:064x}", "left_media_package_id": f"mpkg_{i % 4}",
            "right_media_package_id": f"mpkg_{(i % 4) + 4}", "scope": "cross_video",
            "band": "near", "distance": float(distance), "block_distances": blocks,
            "album_similarity": None, "extractor_version": EXTRACTOR_VERSION,
            "overall": "similar" if similar else "different", "aspects": _aspects(),
            "labelled_at": NOW.isoformat(), "labelled_by": "owner"})
    return records


def test_the_fit_puts_the_thresholds_in_the_labelled_gap() -> None:
    result = fit_sound_policy(_records(40))
    assert result.refused is None and result.policy is not None
    song_fit = result.report["song"]
    assert 0.08 <= song_fit["distance_threshold"] <= 0.14
    assert song_fit["fitted"]["balanced_accuracy"] == 1.0
    assert song_fit["leave_one_out"]["balanced_accuracy"] >= 0.9
    assert "default_warning" in song_fit and "default_sequencing" in song_fit
    policy = result.policy
    assert policy["format"] == "sound-policy-v1"
    assert policy["sequencing"]["contrast_threshold"] == song_fit["distance_threshold"]
    assert policy["sequencing"]["contrast_weight"] == DEFAULT_SEQUENCING_POLICY.weights[
        "contrast"]
    assert policy["song_contrast"]["fallback_similarity"] == pytest.approx(
        1 - song_fit["distance_threshold"], abs=1e-6)
    assert policy["song_contrast"]["warn_percentile"] is None  # no channel reference
    assert policy["distance_weights"] is None  # too few labels to fit block weights
    assert fit_sound_policy(_records(40)).policy == policy  # deterministic


def test_the_percentile_matches_the_threshold_in_the_channel_distribution() -> None:
    reference = [i / 100 for i in range(50, 100)]  # similarities 0.50..0.99
    result = fit_sound_policy(_records(40), song_reference=reference)
    assert result.policy is not None
    threshold = result.policy["song_contrast"]["fallback_similarity"]
    percentile = result.policy["song_contrast"]["warn_percentile"]
    assert percentile == pytest.approx(
        100 * sum(r < threshold for r in reference) / len(reference), abs=0.1)


def test_the_fit_refuses_with_fewer_than_thirty_labels() -> None:
    assert MIN_LABELS_TO_APPLY == 30
    result = fit_sound_policy(_records(29))
    assert result.policy is None
    assert result.refused is not None and "30" in result.refused
    assert result.report["song"]["distance_threshold"] is not None  # still reported
    one_class = [r for r in _records(80) if r["overall"] == "similar"]
    assert fit_sound_policy(one_class).policy is None


def test_records_of_another_extractor_are_left_out() -> None:
    records = _records(40)
    for record in records[:20]:
        record["extractor_version"] = "song-features-v0"
    result = fit_sound_policy(records)
    assert result.report["labels"]["other_extractor"] == 20
    assert result.policy is None  # 20 usable labels: not enough


def test_block_weights_are_fitted_only_with_many_labels() -> None:
    records = _records(120)
    rng = np.random.default_rng(5)
    for record in records:  # only rhythm tells the classes apart; the rest is noise
        rhythm = 0.05 if record["overall"] == "similar" else 0.5
        noise = float(rng.uniform(0.0, 0.3))
        record["block_distances"] = {**dict.fromkeys(DISTANCE_WEIGHTS, noise),
                                     "rhythm": rhythm}
        record["distance"] = combined_distance(record["block_distances"], DISTANCE_WEIGHTS)
    result = fit_sound_policy(records)
    assert result.policy is not None
    weights = result.policy["distance_weights"]
    assert weights is not None and max(weights, key=weights.get) == "rhythm"
    assert sum(weights.values()) == pytest.approx(1.0)
    few = fit_sound_policy(records[:60])
    assert few.policy is not None and few.policy["distance_weights"] is None


def test_album_threshold_is_fitted_from_video_pairs() -> None:
    records = _records(48)
    for i, record in enumerate(records):
        pair = i % 8  # eight video pairs, each with one class
        record["left_media_package_id"], record["right_media_package_id"] = (
            f"mpkg_a{pair}", f"mpkg_b{pair}")
        record["overall"] = "similar" if pair < 4 else "different"
        record["distance"] = 0.05 if pair < 4 else 0.3
        record["album_similarity"] = 0.97 if pair < 4 else 0.85
    result = fit_sound_policy(records)
    assert result.policy is not None
    assert result.policy["song_contrast"]["album_fallback_similarity"] == pytest.approx(0.91)
    few = fit_sound_policy(_records(40))
    assert few.policy is not None
    assert few.policy["song_contrast"]["album_fallback_similarity"] is None
    assert few.report["album"]["fitted"] is False


# --- the policy file at runtime ----------------------------------------------------------

def _written(tmp_path: Path, records: list[dict[str, Any]] | None = None) -> Path:
    result = fit_sound_policy(records or _records(40))
    assert result.policy is not None
    path = tmp_path / "sound-policy.json"
    path.write_text(json.dumps(result.policy), encoding="utf-8")
    return path


def test_a_missing_or_broken_policy_falls_back_to_the_defaults(tmp_path: Path) -> None:
    assert load_sound_policy(tmp_path / "none.json") is None
    broken = tmp_path / "broken.json"
    broken.write_text("[1, 2", encoding="utf-8")
    assert load_sound_policy(broken) is None
    path = _written(tmp_path)
    stale = json.loads(path.read_text(encoding="utf-8"))
    stale["extractor_version"] = "song-features-v0"
    other = tmp_path / "stale.json"
    other.write_text(json.dumps(stale), encoding="utf-8")
    assert load_sound_policy(other) is None


def test_the_loaded_policy_tunes_the_song_check_and_the_sequencer(tmp_path: Path) -> None:
    path = _written(tmp_path)
    tuned = load_sound_policy(path)
    assert tuned is not None and tuned.version.startswith("sound-policy-")
    song_policy = tuned.song_contrast()
    assert song_policy.tuning == tuned.version
    assert song_policy.fallback_similarity == pytest.approx(1 - tuned.contrast_threshold)
    sequencing = tuned.sequencing()
    assert sequencing.version == DEFAULT_SEQUENCING_POLICY.version  # package ids unchanged
    assert sequencing.contrast_threshold == tuned.contrast_threshold
    assert sequencing.to_dict()["tuning"] == tuned.version
    assert DEFAULT_SEQUENCING_POLICY.to_dict()["tuning"] is None

    # The song check reports the tuning and uses the fitted fallback.
    past = history(1)
    report = nearest_past_songs({"new": song(9)}, past, current_release_manifest_id="r",
                                policy=song_policy)
    assert report["tuning"] == tuned.version
    assert report["song_threshold"] == round(song_policy.fallback_similarity, 4)
    assert nearest_past_songs({"new": song(9)}, past, current_release_manifest_id="r",
                              )["tuning"] is None
    assert DEFAULT_SONG_CONTRAST_POLICY.tuning is None

    pool = [_with(item, song(60 + i)) for i, item in enumerate(_pool())]
    total = 60 * len(pool) - 2 * (len(pool) - 1)
    result = sequence_tracks(pool, duration_range=DurationRangeSeconds(
        min_seconds=total, max_seconds=total), transition_offset_seconds=-2.0,
        policy=sequencing)
    assert result.report["policy"]["tuning"] == tuned.version
    assert result.report["policy"]["contrast_threshold"] == tuned.contrast_threshold


def test_p6_assembly_loads_the_policy_file_and_records_its_version(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.support.media_db import create_media_engine, media_session
    from tests.unit.test_media_art_inbox_assembly import _assemble

    def assemble() -> Any:
        engine = create_media_engine(static_pool=True)
        try:
            return _assemble(lambda: media_session(engine), None)[0]
        finally:
            engine.dispose()

    monkeypatch.setenv("PLM_SOUND_POLICY_FILE", str(tmp_path / "absent.json"))
    plain = assemble()
    assert plain.render_report["sequencing"]["policy"]["tuning"] is None
    path = _written(tmp_path)
    monkeypatch.setenv("PLM_SOUND_POLICY_FILE", str(path))
    tuned = assemble()
    version = json.loads(path.read_text(encoding="utf-8"))["version"]
    assert tuned.render_report["sequencing"]["policy"]["tuning"] == version
    assert tuned.render_report["album_texture"]["song_contrast"]["tuning"] == version
    assert tuned.package_version == plain.package_version


def test_the_channel_reference_is_what_the_song_check_compares_with() -> None:
    past = history(4)
    songs, albums = reference_similarities(past)
    assert len(songs) == 24 and len(albums) == 4
    report = nearest_past_songs({"new": song(9)}, past, current_release_manifest_id="r")
    assert report["song_threshold_basis"] == "channel_percentile"
    assert report["song_threshold"] == round(float(np.percentile(songs, 99.0)), 4)


def test_a_wider_tuned_contrast_threshold_moves_moderately_alike_songs_apart() -> None:
    pool = _pool()
    a1 = song(40)
    moderate = song(41, like=a1, noise=0.35)
    distance = song_distance(a1, moderate)
    assert distance is not None and distance > DEFAULT_SEQUENCING_POLICY.contrast_threshold
    sounds = {"a1": a1, "a2": moderate, "b": song(42), "c": song(43)}
    pool = [_with(item, sounds[item.candidate_id]) for item in pool]
    total = 60 * len(pool) - 2 * (len(pool) - 1)
    window = DurationRangeSeconds(min_seconds=total, max_seconds=total)
    default = sequence_tracks(pool, duration_range=window, transition_offset_seconds=-2.0)
    assert _adjacent(default.order, "a1", "a2")
    wide = replace(DEFAULT_SEQUENCING_POLICY, contrast_threshold=distance * 2,
                   weights={**DEFAULT_SEQUENCING_POLICY.weights, "contrast": 2.0})
    tuned = sequence_tracks(pool, duration_range=window, transition_offset_seconds=-2.0,
                            policy=wide)
    assert not _adjacent(tuned.order, "a1", "a2")
