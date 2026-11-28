"""Sequencing contrast (variety plan 1.6): near-alike songs are kept apart, distinct songs
keep their smooth key / tempo / energy order, deterministically."""

from __future__ import annotations

from dataclasses import replace
from itertools import pairwise

from media_factory.audio.song_features import SongAudioFeatures, song_distance
from media_factory.playlist.sequencer import (
    DEFAULT_SEQUENCING_POLICY,
    SequenceItem,
    sequence_tracks,
)
from plm_contracts.seams.c3 import DurationRangeSeconds

from tests.unit.test_media_sequencer import _item
from tests.unit.test_media_song_contrast import song

THRESHOLD = DEFAULT_SEQUENCING_POLICY.contrast_threshold


def _with(item: SequenceItem, sound: SongAudioFeatures | None) -> SequenceItem:
    return replace(item, features=replace(item.features, sound=sound))


def _run(pool: list[SequenceItem]) -> tuple[str, ...]:
    total = 60 * len(pool) - 2 * (len(pool) - 1)
    return sequence_tracks(pool, duration_range=DurationRangeSeconds(
        min_seconds=total, max_seconds=total), transition_offset_seconds=-2.0).order


def _adjacent(order: tuple[str, ...], a: str, b: str) -> bool:
    return any({x, y} == {a, b} for x, y in pairwise(order))


def _pool() -> list[SequenceItem]:
    # a1 and a2 share key and tempo, so the smoothest order plays them back to back;
    # b and c are two Camelot steps away on either side.
    return [_item("a1", camelot="8B"), _item("a2", camelot="8B"),
            _item("b", camelot="10B"), _item("c", camelot="6B")]


def test_distinct_songs_keep_the_smooth_order() -> None:
    pool = _pool()
    smooth = _run(pool)
    assert _adjacent(smooth, "a1", "a2")
    sounds = {item.candidate_id: song(10 + i) for i, item in enumerate(pool)}
    assert all((song_distance(sounds["a1"], other) or 0) > THRESHOLD
               for name, other in sounds.items() if name != "a1")
    assert _run([_with(i, sounds[i.candidate_id]) for i in pool]) == smooth


def test_near_alike_adjacent_songs_are_separated() -> None:
    pool = _pool()
    a1 = song(1)
    sounds = {"a1": a1, "a2": song(2, like=a1, noise=0.03), "b": song(3), "c": song(4)}
    near = song_distance(sounds["a1"], sounds["a2"])
    assert near is not None and near < THRESHOLD / 2
    measured = [_with(i, sounds[i.candidate_id]) for i in pool]
    order = _run(measured)
    assert not _adjacent(order, "a1", "a2")
    # Deterministic and independent of the input order.
    assert _run(list(reversed(measured))) == order
    result = sequence_tracks(measured, duration_range=DurationRangeSeconds(
        min_seconds=234, max_seconds=234), transition_offset_seconds=-2.0)
    assert all("contrast" in t for t in result.report["transitions"])
    assert result.report["policy"]["contrast_threshold"] == THRESHOLD


def test_an_unmeasured_sound_costs_no_contrast() -> None:
    pool = _pool()
    assert _run([_with(i, None) for i in pool]) == _run(pool)
