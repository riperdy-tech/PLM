"""P3 inside the brand's identity: focus-electronic templates, sub-styles and tempo bounds.

ADR-0044 (amendment 2026-11-01): the channel is instrumental deep-focus electronic music,
70–110 BPM on every track, in nine sub-styles, as 20–30 min videos. These tests run P3's
own genome engine, experiment designer and materializer.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from experiments.domain.enums import VocalGender, VocalMode
from experiments.experiments.engine import design_experiment
from experiments.genome.engine import (
    TEMPLATES_PATH,
    TemplateLibrary,
    TemplateLibraryError,
    brief_template,
    build_genome_from_directive,
    default_template_library,
)
from experiments.ingestion.p2_adapter import AdaptedDirective, adapt_directive
from experiments.materialization.builder import extend_package, materialize_package
from experiments.validation.engine import promote_to_validated, validate_experiment
from media_factory.visuals.worlds import WORLDS
from plm_contracts.seams.c2 import ProductionDirectivePayload

from tests.support.seams import directive_fields

FIXED_NOW = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)

SUB_STYLES = (
    "future_garage_focus", "soft_cyber_electronica", "minimal_pulse", "ambient_breakbeat",
    "downtempo_synth", "deep_work_chillstep", "restrained_retro_future", "organic_electronic",
    "piano_synth_concentration",
)
FOCUS_WORLDS = {
    "minimal_desk_monolith", "rainy_night_desk", "sunrise_home_office", "late_night_library",
    "city_apartment_night", "snowy_cabin_desk", "train_window_journey",
}
"""P6's focus-identity worlds: everyday places people work in (ADR-0044 amendment
2026-11-17)."""
OUT_OF_IDENTITY = ("vinyl", "crackle", "trap", "808", "neon", "vocal", "choir", "drop")


def _focus(brief: dict[str, Any], *, directive_id: str = "dir_focus_001",
           allocation_type: str = "exploit", quantity: int = 2) -> AdaptedDirective:
    return adapt_directive(ProductionDirectivePayload.build(**directive_fields(
        directive_id=directive_id, allocation_type=allocation_type, quantity=quantity,
        brief={"use_case": ["study_focus"], "vocal_mode": "instrumental", **brief},
    )).to_wire())


def _raw_library() -> dict[str, Any]:
    with TEMPLATES_PATH.open(encoding="utf-8") as handle:
        data: dict[str, Any] = json.load(handle)
    return data


def test_every_focus_template_is_instrumental_and_inside_the_identity() -> None:
    library = default_template_library()
    assert library.subgenres("focus_electronic") == tuple(sorted(SUB_STYLES))
    templates = [library.for_genre("focus_electronic"),
                 *(library.for_subgenre("focus_electronic", s) for s in SUB_STYLES)]
    assert len({t.template_name for t in templates}) == 10
    for template in templates:
        genome = template.genome
        assert genome.genre == "focus_electronic"
        assert genome.vocal_mode is VocalMode.INSTRUMENTAL
        assert genome.vocal_gender is VocalGender.NONE
        assert genome.language == "instrumental"
        assert genome.lyric_density == "instrumental"
        assert genome.energy.value in ("low", "medium")
        assert 70 <= genome.bpm.min_bpm <= genome.bpm.max_bpm <= 110
        assert template.bpm_limits is not None
        assert (template.bpm_limits.min_bpm, template.bpm_limits.max_bpm) == (70, 110)
        # inside manual supply's 90-300 s per-song limits
        assert 90 <= genome.track_duration.min_seconds <= genome.track_duration.max_seconds <= 300
        assert (genome.playlist_duration.min_seconds,
                genome.playlist_duration.max_seconds) == (1200, 1800)
        assert genome.hook_profile != "vocal_refrain"
        assert genome.thumbnail_family != "illustrated_lofi"
        assert genome.song_structure != "build_drop_breakdown"
        assert genome.visual_world in FOCUS_WORLDS and genome.visual_world in WORLDS
        assert set(template.alternatives["visual_world"]) == FOCUS_WORLDS
        sound = " ".join((*genome.instrumentation_profile, genome.production_style))
        assert not any(word in sound for word in OUT_OF_IDENTITY), template.template_name
    children = templates[1:]
    assert len({t.genome.instrumentation_profile for t in children}) == 9
    assert len({t.genome.bpm.target_bpm for t in children}) == 9
    assert {t.genome.subgenre for t in children} == set(SUB_STYLES)
    assert len({t.genome.visual_world for t in children}) >= 6


@pytest.mark.parametrize("sub_style", SUB_STYLES)
def test_a_briefs_subgenre_selects_its_sub_style_template(sub_style: str) -> None:
    directive = _focus({"genre": "focus_electronic", "subgenre": sub_style})
    template, note = brief_template(directive)
    assert note is None
    genome = build_genome_from_directive(directive)
    assert genome.subgenre == sub_style
    assert genome == template.genome.model_copy(update={"use_case": ("study_focus",)})


def test_an_inferred_focus_genre_still_takes_the_sub_style() -> None:
    """A P1 focus arm often names no genre: P3 infers focus_electronic, then the sub-style."""
    genome = build_genome_from_directive(_focus({"subgenre": "Minimal Pulse"}))
    assert (genome.genre, genome.subgenre) == ("focus_electronic", "minimal_pulse")
    assert genome.bpm.target_bpm == 102


def test_no_subgenre_gets_a_chosen_sub_style_and_an_unlisted_one_is_recorded() -> None:
    """A brief without a sub-style still gets one of the nine, not the plain base, so a
    genre-less focus arm does not sound the same in every video (ADR-0044, revised)."""
    library = default_template_library()
    for directive_id in ("dir_a", "dir_b", "dir_c"):
        directive = _focus({}, directive_id=directive_id)
        template, note = brief_template(directive)
        sub = template.genome.subgenre
        assert sub in SUB_STYLES
        assert note == f"subgenre_chosen:{sub}->{template.template_name}"
        assert build_genome_from_directive(directive).subgenre == sub
    directive = _focus({"subgenre": "lofi_hip_hop"})
    template, note = brief_template(directive)
    assert template.genome.subgenre in SUB_STYLES
    assert template.template_name != library.for_genre("focus_electronic").template_name
    assert note == f"subgenre_unmatched:lofi_hip_hop->{template.template_name}"
    exp = design_experiment(directive, build_genome_from_directive(directive),
                            created_at=FIXED_NOW)
    assert note in exp.design_notes


def test_a_named_sub_style_carries_no_note() -> None:
    directive = _focus({"subgenre": "minimal_pulse"})
    exp = design_experiment(directive, build_genome_from_directive(directive),
                            created_at=FIXED_NOW)
    assert not any(n.startswith("subgenre_") for n in exp.design_notes)


def test_the_chosen_sub_style_skips_the_recent_videos() -> None:
    library = default_template_library()
    recent = SUB_STYLES[:8]
    assert library.choose_subgenre("focus_electronic", "dir_x", recent) == SUB_STYLES[8]
    # every sub-style used: the one used longest ago comes back first
    order = ("minimal_pulse", *(s for s in SUB_STYLES if s != "minimal_pulse"))
    assert library.choose_subgenre("focus_electronic", "dir_x", order) == order[-1]
    assert library.choose_subgenre("rnb", "dir_x", ()) is None


def test_nine_consecutive_genre_less_videos_use_all_nine_sub_styles() -> None:
    """Over HTTP and the shared DB: each new focus experiment reads the previous runs from
    channel memory (still in flight here), so nine in a row never repeat a sub-style."""
    from experiments.api.app import create_app
    from experiments.config import load_experiments_settings
    from fastapi.testclient import TestClient
    from plm_platform.config import load_settings
    from sqlalchemy.orm import sessionmaker

    from tests.support.channel_memory_db import create_memory_engine, insert_row
    from tests.unit.experiments.test_api_endpoints import ENV_WITH_TOKEN

    settings = load_experiments_settings(platform=load_settings(env=dict(ENV_WITH_TOKEN)))
    engine = create_memory_engine()
    factory = sessionmaker(bind=engine)
    client = TestClient(create_app(session_factory=factory, settings=settings))
    chosen = []
    for index in range(9):
        with engine.begin() as conn:  # the pipeline started the run before P3 designs it
            insert_row(conn, "ops", "pipeline_runs", workflow_id=f"wf-{index}",
                       directive_id=f"dir_rotation_{index}", brand_id="longform_signal",
                       state="RESEARCHED", last_sequence=1,
                       created_at=FIXED_NOW.replace(minute=index),
                       updated_at=FIXED_NOW.replace(minute=index))
        wire = ProductionDirectivePayload.build(**directive_fields(
            directive_id=f"dir_rotation_{index}", decision_id=f"dec_rotation_{index}",
            brief={"use_case": ["study_focus"], "vocal_mode": "instrumental"},
        )).to_wire()
        response = client.post("/experiments/v1/experiments",
                               headers={"X-PLM-Service-Token": "experiments-seam-token"},
                               json={"directive": wire})
        assert response.status_code == 200, response.text
        notes = response.json()["experiment"]["design_notes"]
        chosen.append(next(n for n in notes if n.startswith("subgenre_chosen:")
                           ).split(":")[1].split("->")[0])
    assert sorted(chosen) == sorted(SUB_STYLES)


def test_another_genre_ignores_the_subgenre_as_before() -> None:
    directive = adapt_directive(ProductionDirectivePayload.build(**directive_fields(
        brief={"genre": "rnb", "subgenre": "neo_soul"})).to_wire())
    assert brief_template(directive) == (default_template_library().for_genre("rnb"), None)


@pytest.mark.parametrize("sub_style", SUB_STYLES)
@pytest.mark.parametrize("level", ["exploit", "adjacent_explore", "radical_explore"])
def test_bpm_treatments_never_leave_70_to_110(sub_style: str, level: str) -> None:
    directive = _focus({"subgenre": sub_style}, allocation_type=level, quantity=12)
    genome = build_genome_from_directive(directive)
    exp = design_experiment(directive, genome, target_variable="bpm", created_at=FIXED_NOW)
    bpms = [t.variable_assignments["bpm"] for t in exp.treatments]
    assert len(bpms) >= 2
    for bpm in bpms:
        assert 70 <= bpm["min_bpm"] <= bpm["target_bpm"] <= bpm["max_bpm"] <= 110, (
            sub_style, level, bpm)


def test_bpm_limits_cut_a_shift_instead_of_dropping_the_variable() -> None:
    """The 15 % radical shift of the chillstep target (74) is 11: +11 is offered, -11 (63,
    sleep tempo) is not, and the smaller shifts still give treatments."""
    directive = _focus({"subgenre": "deep_work_chillstep"},
                       allocation_type="radical_explore", quantity=12)
    exp = design_experiment(directive, build_genome_from_directive(directive),
                            target_variable="bpm", created_at=FIXED_NOW)
    targets = {t.variable_assignments["bpm"]["target_bpm"] for t in exp.treatments}
    assert 74 + 11 in targets and 74 - 11 not in targets


def test_template_bpm_outside_its_limits_is_refused_at_load() -> None:
    raw = _raw_library()
    raw["templates"]["focus_minimal_pulse"]["bpm"] = {
        "min_bpm": 100, "max_bpm": 124, "target_bpm": 120}
    with pytest.raises(TemplateLibraryError, match="bpm_limits"):
        TemplateLibrary(raw)


def test_unknown_sub_style_template_is_refused_at_load() -> None:
    raw = _raw_library()
    raw["subgenre_templates"]["by_genre"]["focus_electronic"]["minimal_pulse"] = "nope"
    with pytest.raises(TemplateLibraryError, match="missing template"):
        TemplateLibrary(raw)
    raw = _raw_library()
    raw["subgenre_templates"]["by_genre"]["focus_electronic"]["minimal_pulse"] = (
        "focus_organic_electronic")
    with pytest.raises(TemplateLibraryError, match="of focus_electronic/organic_electronic"):
        TemplateLibrary(raw)
    raw = _raw_library()
    raw["subgenre_templates"]["by_genre"]["polka"] = {"oompah": "focus_minimal_pulse"}
    with pytest.raises(TemplateLibraryError, match="no template"):
        TemplateLibrary(raw)


def test_a_sub_style_package_keeps_its_sound_through_a_top_up() -> None:
    directive = _focus({"subgenre": "organic_electronic"})
    genome = build_genome_from_directive(directive)
    exp = design_experiment(directive, genome, created_at=FIXED_NOW)
    exp = promote_to_validated(exp, validate_experiment(exp, genome))
    package = materialize_package(exp, exp.treatments[0], genome, created_at=FIXED_NOW)
    # 20-30 min at 210 s tracks: ceil(1200/210) = 6 base + ceil(6 * 0.25) = 2 spares
    assert len(package.track_specs) == 8
    _, extra = extend_package(package, count=2, idempotency_key="k", created_at=FIXED_NOW)
    organic_leads = {"kalimba", "marimba", "nylon_guitar", "soft_flute", "handpan",
                     "felt_piano", "wooden_mallet_synth", "acoustic_guitar_harmonics"}
    for spec in (*package.track_specs, *extra):
        arrangement = spec.creative_latitude["track_arrangement"]
        assert arrangement["subgenre"] == "organic_electronic"
        assert arrangement["lead_instrument"] in organic_leads
        assert spec.creative_latitude["energy"] in ("low", "medium")
        assert 84 <= spec.bounded_preferences.bpm <= 108  # the sub-style's own range
        assert spec.vocal_spec == {"vocal_mode": "instrumental", "vocal_gender": "none"}


def test_tracks_vary_their_tempo_inside_the_genome_range_reproducibly() -> None:
    """Review 2026-11-26: every track got the template's target BPM, so a whole video
    (and the channel) sat on one tempo. The first track keeps the target; the others
    take seeded tempos inside the genome's range, the same on every rebuild. (A manual
    supply run is control-only: no treatment tests tempo.)"""
    directive = _focus({"subgenre": "organic_electronic"})
    genome = build_genome_from_directive(directive)
    exp = design_experiment(directive, genome, created_at=FIXED_NOW, control_only=True)
    exp = promote_to_validated(exp, validate_experiment(exp, genome))
    package = materialize_package(exp, exp.treatments[0], genome, created_at=FIXED_NOW)
    again = materialize_package(exp, exp.treatments[0], genome, created_at=FIXED_NOW)
    bpms = [spec.bounded_preferences.bpm for spec in package.track_specs]
    assert bpms == [spec.bounded_preferences.bpm for spec in again.track_specs]
    assert bpms[0] == genome.bpm.target_bpm == 96
    assert all(genome.bpm.min_bpm <= bpm <= genome.bpm.max_bpm for bpm in bpms)
    assert len(set(bpms)) >= 3
    _, extra = extend_package(package, count=2, idempotency_key="k", created_at=FIXED_NOW)
    assert all(genome.bpm.min_bpm <= s.bounded_preferences.bpm <= genome.bpm.max_bpm
               for s in extra)


def test_a_bpm_experiment_keeps_one_tempo_per_package() -> None:
    """When tempo is what the experiment tests, a package keeps its treatment's tempo."""
    directive = _focus({"subgenre": "organic_electronic"}, quantity=3)
    genome = build_genome_from_directive(directive)
    exp = design_experiment(directive, genome, target_variable="bpm", created_at=FIXED_NOW)
    exp = promote_to_validated(exp, validate_experiment(exp, genome))
    for treatment in exp.treatments:
        package = materialize_package(exp, treatment, genome, created_at=FIXED_NOW)
        assert len({spec.bounded_preferences.bpm for spec in package.track_specs}) == 1


@pytest.mark.parametrize("sub_style", SUB_STYLES)
def test_energy_treatments_never_leave_low_or_medium(sub_style: str) -> None:
    """A radical energy step is two ladder steps; focus music stays low or medium."""
    directive = _focus({"subgenre": sub_style}, allocation_type="radical_explore", quantity=12)
    genome = build_genome_from_directive(directive)
    exp = design_experiment(directive, genome, target_variable="energy", created_at=FIXED_NOW)
    energies = {t.variable_assignments["energy"] for t in exp.treatments}
    assert energies <= {"low", "medium"}, (sub_style, energies)


def test_template_energy_outside_its_limits_is_refused_at_load() -> None:
    raw = _raw_library()
    raw["templates"]["focus_minimal_pulse"]["energy"] = "high"
    with pytest.raises(TemplateLibraryError, match="energy_limits"):
        TemplateLibrary(raw)


def test_a_recently_used_visual_world_is_rotated_to_a_fresh_one() -> None:
    """Growth spec 2026-11-03 (variation): consecutive videos must not share a visual
    world. The sub-style's own world is kept while it is fresh; once it appears among the
    genre's recent worlds P3 takes an unused alternative, else the one used longest ago.
    A world the brief names is kept as named."""
    directive = _focus({"subgenre": "future_garage_focus"})
    default = build_genome_from_directive(directive).visual_world
    assert default == "rainy_night_desk"
    assert build_genome_from_directive(
        directive, recent_visual_worlds=("late_night_library",)).visual_world == default

    fresh = build_genome_from_directive(directive, recent_visual_worlds=(default,))
    assert fresh.visual_world in FOCUS_WORLDS - {default}

    newest_first = ("rainy_night_desk", "sunrise_home_office", "late_night_library",
                    "minimal_desk_monolith", "city_apartment_night", "snowy_cabin_desk",
                    "train_window_journey")
    assert build_genome_from_directive(
        directive, recent_visual_worlds=newest_first).visual_world == "train_window_journey"

    named = _focus({"subgenre": "future_garage_focus", "visual_world": "snowy_cabin_desk"})
    assert build_genome_from_directive(named).visual_world == "snowy_cabin_desk"


def test_a_brief_world_is_kept_only_inside_the_templates_worlds_and_when_fresh() -> None:
    """Review #36: P2's brief world comes from P1 title words ("rainy" -> rainy_city,
    "neon" -> neon_tokyo) and was used as is, bypassing the focus worlds and the
    recent-worlds rule. A brief world is kept only if the template allows it and it is
    not recent; otherwise P3 picks a fresh focus world."""
    off_identity = _focus({"subgenre": "future_garage_focus", "visual_world": "neon_tokyo"})
    assert build_genome_from_directive(off_identity).visual_world == "rainy_night_desk"
    recent = _focus({"subgenre": "future_garage_focus", "visual_world": "snowy_cabin_desk"})
    fresh = build_genome_from_directive(recent, recent_visual_worlds=("snowy_cabin_desk",))
    assert fresh.visual_world in FOCUS_WORLDS - {"snowy_cabin_desk"}
    both = build_genome_from_directive(
        off_identity, recent_visual_worlds=("rainy_night_desk",))
    assert both.visual_world in FOCUS_WORLDS - {"rainy_night_desk"}


def test_p1_moods_and_languages_never_leave_the_focus_identity() -> None:
    """Review #43: P3 took P1's mood and language unchecked (sensual, romantic, "korean"
    on an instrumental spec). Moods outside the template's focus moods are dropped (none
    left: the template's), and an instrumental genome's language is instrumental."""
    directive = _focus({"subgenre": "minimal_pulse", "mood": ["sensual", "calm", "romantic"],
                        "language": "korean"})
    genome = build_genome_from_directive(directive)
    assert genome.mood == ("calm",)
    assert genome.language == "instrumental"
    only_off = build_genome_from_directive(
        _focus({"subgenre": "minimal_pulse", "mood": ["sensual", "dark"]}))
    assert only_off.mood == default_template_library().for_subgenre(
        "focus_electronic", "minimal_pulse").genome.mood
    template = default_template_library().for_genre("focus_electronic")
    assert template.mood_limits is not None and "sensual" not in template.mood_limits


def test_template_mood_outside_its_limits_is_refused_at_load() -> None:
    raw = _raw_library()
    raw["templates"]["focus_minimal_pulse"]["mood"] = ["sensual"]
    with pytest.raises(TemplateLibraryError, match="mood_limits"):
        TemplateLibrary(raw)


def _scores(**styles: tuple[float, int, str]) -> Any:
    """Channel results per sub-style (watch minutes per 1,000 impressions, impressions,
    verdict) against three neutral videos."""
    from plm_platform.channel_performance import MeasuredVideo, score_styles

    videos = [MeasuredVideo(f"n{i}", None, "ok", 20, 1000, 250.0) for i in range(3)]
    videos += [MeasuredVideo(f"v-{name}", name, verdict, 10, impressions, wti)
               for name, (wti, impressions, verdict) in styles.items()]
    return score_styles(videos)


def test_with_youtube_results_the_sub_style_follows_what_performs() -> None:
    """Owner 2026-12-04: for an arm that names no sub-style, P3 draws among the sub-styles
    outside the recent window by their YouTube results; a proven one wins most often, a
    weak one loses to styles never tried."""
    from experiments.genome.engine import SubgenrePerformance

    library = default_template_library()
    performance = SubgenrePerformance(scores=_scores(
        minimal_pulse=(2500.0, 20000, "ok"), future_garage_focus=(20.0, 20000, "ok")),
        window=3)
    picks = [library.choose_subgenre("focus_electronic", f"dir_{i}", (), performance)
             for i in range(60)]
    assert picks.count("minimal_pulse") > 30
    assert picks.count("future_garage_focus") < 3
    assert len(set(picks)) > 2  # styles never tried are still explored
    # the same directive always gets the same sub-style
    assert library.choose_subgenre("focus_electronic", "dir_1", (), performance) == picks[1]


def test_with_youtube_results_the_recent_window_still_holds_unless_double_down() -> None:
    from experiments.genome.engine import SubgenrePerformance

    library = default_template_library()
    recent = ("minimal_pulse", "deep_work_chillstep", "future_garage_focus")
    strong = SubgenrePerformance(scores=_scores(minimal_pulse=(2500.0, 20000, "ok")))
    picks = {library.choose_subgenre("focus_electronic", f"d{i}", recent, strong)
             for i in range(30)}
    assert not picks & set(recent)
    doubled = SubgenrePerformance(scores=_scores(
        minimal_pulse=(2500.0, 20000, "double_down")))
    doubled_picks = [library.choose_subgenre("focus_electronic", f"d{i}", recent, doubled)
                     for i in range(30)]
    assert "minimal_pulse" in doubled_picks
    assert not set(doubled_picks) & {"deep_work_chillstep", "future_garage_focus"}


def test_without_measured_videos_the_old_rotation_stays() -> None:
    from experiments.genome.engine import SubgenrePerformance
    from plm_platform.channel_performance import EMPTY

    library = default_template_library()
    recent = SUB_STYLES[:8]
    assert library.choose_subgenre("focus_electronic", "dir_x", recent,
                                   SubgenrePerformance(scores=EMPTY)) == SUB_STYLES[8]
