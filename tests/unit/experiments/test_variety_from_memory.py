"""P3 reads channel memory (variety plan 2026-11-28 §1.4 arrangement, §1.5 rotations)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from experiments.experiments.engine import design_experiment
from experiments.genome.engine import build_genome_from_directive
from experiments.ingestion.p2_adapter import AdaptedDirective, adapt_directive
from experiments.materialization.arrangements import arrangement_direction
from experiments.materialization.builder import extend_package, materialize_package
from experiments.storage.repositories import design_history, recent_arrangements
from experiments.validation.engine import promote_to_validated, validate_experiment
from plm_contracts.seams.c2 import ProductionDirectivePayload
from plm_platform.channel_memory import MemoryWindows
from sqlalchemy.orm import Session

from tests.support.channel_memory_db import create_memory_engine, seed_in_flight, seed_upload
from tests.support.seams import directive_fields

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def _focus(brief: dict[str, Any], directive_id: str = "dir_variety_001") -> AdaptedDirective:
    return adapt_directive(ProductionDirectivePayload.build(**directive_fields(
        directive_id=directive_id, allocation_type="exploit", quantity=2,
        brief={"use_case": ["study_focus"], "vocal_mode": "instrumental", **brief},
    )).to_wire())


def _package(genome: Any, directive: AdaptedDirective, **kwargs: Any) -> Any:
    exp = design_experiment(directive, genome, created_at=NOW, control_only=True)
    exp = promote_to_validated(exp, validate_experiment(exp, genome))
    return materialize_package(exp, exp.treatments[0], genome, created_at=NOW, **kwargs)


def _combos(package: Any) -> list[tuple[str, str, str]]:
    return [(a["lead_instrument"], a["texture"], a["energy_shape"])
            for a in (s.creative_latitude["track_arrangement"] for s in package.track_specs)]


def test_packaging_rotates_least_recently_used_when_history_is_given() -> None:
    """Under manual supply P3 designs only the control package, so thumbnail style,
    motion profile and title type were the template's every video."""
    directive = _focus({"subgenre": "minimal_pulse"})
    plain = build_genome_from_directive(directive)
    assert build_genome_from_directive(directive, recent_packaging=None) == plain
    used = {"visual_motion_profile": ("slow_parallax", "static_ambient"),
            "thumbnail_family": ("cinematic_workspace_vista", "electric_city_night",
                                 "desk_instrument_still_life", "monumental_minimal",
                                 "kinetic_journey_window"),
            "title_archetype": ("activity_genre", "mood_context")}
    rotated = build_genome_from_directive(directive, recent_packaging=used)
    assert rotated.visual_motion_profile == "subtle_loop"
    assert rotated.thumbnail_family == "cozy_retreat_desk"
    assert rotated.title_archetype == "scene_duration"
    everything = {"visual_motion_profile": ("subtle_loop", "slow_parallax", "static_ambient")}
    assert build_genome_from_directive(
        directive, recent_packaging=everything).visual_motion_profile == "static_ambient"
    assert build_genome_from_directive(directive, recent_packaging=used) == rotated


def test_a_package_avoids_song_characters_of_recent_videos() -> None:
    directive = _focus({"subgenre": "organic_electronic"})
    genome = build_genome_from_directive(directive)
    plain = _package(genome, directive)
    recent = set(_combos(plain)[:4])
    avoided = _package(genome, directive, recent_arrangements=recent)
    assert not recent & set(_combos(avoided))
    assert len(set(_combos(avoided))) == len(avoided.track_specs)
    # leads still rotate as before: only the (texture, energy shape) pair moves on
    assert [c[0] for c in _combos(avoided)] == [c[0] for c in _combos(plain)]
    again = _package(genome, directive, recent_arrangements=recent)
    assert _combos(again) == _combos(avoided)  # deterministic given the history
    # a top-up keeps clear of the package's own songs as stored
    _, extra = extend_package(avoided, count=3, idempotency_key="k", created_at=NOW)
    combos = [(s.creative_latitude["track_arrangement"]["lead_instrument"],
               s.creative_latitude["track_arrangement"]["texture"],
               s.creative_latitude["track_arrangement"]["energy_shape"]) for s in extra]
    assert not set(combos) & set(_combos(avoided))


def test_history_that_uses_every_pair_falls_back_to_the_package_rule() -> None:
    every = {(lead, texture, shape)
             for lead in ("kalimba", "marimba", "nylon_guitar", "soft_flute", "handpan",
                          "felt_piano", "wooden_mallet_synth", "acoustic_guitar_harmonics")
             for texture in ("morning birdsong far away", "leaves in a soft breeze",
                             "wooden room warmth", "flowing stream hush",
                             "sunlit dust in the air", "soft footsteps on wood",
                             "garden morning air")
             for shape in ("slow gentle build", "steady even flow", "gentle swell and fade",
                           "soft rise then settle", "slow breathing dynamics",
                           "gradual unfolding layers")}
    plain = [arrangement_direction("pkg", i, (), genre="focus_electronic",
                                   subgenre="organic_electronic") for i in range(4)]
    full = [arrangement_direction("pkg", i, (), genre="focus_electronic",
                                  subgenre="organic_electronic", avoid=every) for i in range(4)]
    assert [(d["texture"], d["energy_shape"]) for d in full] == [
        (d["texture"], d["energy_shape"]) for d in plain]


def test_the_title_spec_carries_a_real_concept() -> None:
    """Plan §1.5: the concept was "{mood} {genre} for {use_case}" for every focus video."""
    directive = _focus({"subgenre": "future_garage_focus"})
    package = _package(build_genome_from_directive(directive), directive)
    concept = package.title_spec.formatting_pattern
    scene = package.track_specs[0].creative_latitude["track_arrangement"]["scene"]
    assert "{" not in concept
    assert concept == f"Future garage focus · rainy night desk · {scene}"
    assert len(concept) <= 128


def test_a_design_reads_the_brands_videos_and_runs_in_flight() -> None:
    """Gate R5 2026-11-10: runs started together design before either materializes, so a
    run in flight counts with the world chosen at design. A cancelled run and another
    brand's videos never count; the design's own run is left out."""
    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1, subgenre="minimal_pulse", world="rainy_night_desk",
                    motion="static_ambient", thumbnail_style="monumental_minimal",
                    title_type="mood_context")
        seed_upload(conn, 2, brand_id="brand_b", subgenre="organic_electronic",
                    world="snowy_cabin_desk")
        seed_in_flight(conn, 3, subgenre="downtempo_synth", world="late_night_library")
        seed_in_flight(conn, 4, state="CANCELLED", subgenre="ambient_breakbeat",
                       world="sunrise_home_office")
        seed_in_flight(conn, 5, designed=False)  # the run being designed now
        history = design_history(Session(bind=conn), directive_id="dir-5",
                                 genre="focus_electronic")
    assert history.subgenres == ("downtempo_synth", "minimal_pulse")
    assert history.visual_worlds == ("late_night_library", "rainy_night_desk")
    assert history.packaging["visual_motion_profile"] == ("slow_parallax", "static_ambient")
    assert history.packaging["thumbnail_family"] == ("monumental_minimal",)
    assert history.packaging["title_archetype"] == ("mood_context",)


def test_recent_arrangements_are_the_sub_styles_last_videos_songs() -> None:
    def song(lead: str) -> dict[str, str]:
        return {"lead": lead, "texture": "quiet room tone", "energy_shape": "steady even flow"}

    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1, subgenre="minimal_pulse", songs=[song("old_lead")])
        seed_upload(conn, 2, subgenre="minimal_pulse", songs=[song("sine_pluck")])
        seed_upload(conn, 3, subgenre="organic_electronic", songs=[song("kalimba")])
        seed_upload(conn, 4, subgenre="minimal_pulse", songs=[song("felt_piano")])
        found = recent_arrangements(Session(bind=conn), brand_id="brand_a",
                                    subgenre="minimal_pulse", experiment_id="exp-4",
                                    windows=MemoryWindows(arrangement=1))
    assert found == {("sine_pluck", "quiet room tone", "steady even flow")}
