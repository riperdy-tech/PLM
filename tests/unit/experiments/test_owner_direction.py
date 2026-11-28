"""P3 honours the owner's video brief from the Studio's Start (variety plan 2026-11-28 §2.1)
when it fits the template and the recent rules; otherwise P3 chooses as without one."""

from __future__ import annotations

from typing import Any

from experiments.api.app import create_app
from experiments.config import load_experiments_settings
from experiments.genome.engine import (
    build_genome_from_directive,
    packaging_gap,
    resolve_direction,
)
from fastapi.testclient import TestClient
from plm_platform.config import load_settings
from sqlalchemy.orm import sessionmaker

from tests.support.experiments_db import create_experiments_engine
from tests.unit.experiments.test_api_endpoints import ENV_WITH_TOKEN
from tests.unit.experiments.test_variety_from_memory import _focus

HEADERS = {"X-PLM-Service-Token": "experiments-seam-token"}


def test_a_brief_inside_the_template_and_away_from_recent_videos_is_honoured() -> None:
    directive = _focus({"subgenre": "minimal_pulse"})
    honoured, concept, notes = resolve_direction(
        directive, {"visual_world": "snowy_cabin_desk", "thumbnail_family": "cozy_retreat_desk",
                    "visual_motion_profile": "subtle_loop",
                    "concept": "A quiet snowed-in desk where a long task finally gives"},
        recent_visual_worlds=("rainy_night_desk",),
        recent_packaging={"thumbnail_family": ("monumental_minimal",),
                          "visual_motion_profile": ("slow_parallax",)})
    assert honoured == {"visual_world": "snowy_cabin_desk",
                        "thumbnail_family": "cozy_retreat_desk",
                        "visual_motion_profile": "subtle_loop"}
    assert concept == "A quiet snowed-in desk where a long task finally gives"
    assert "direction_honoured:concept" in notes
    genome = build_genome_from_directive(
        directive, recent_visual_worlds=("rainy_night_desk",),
        recent_packaging={"visual_motion_profile": ("slow_parallax",)}, directed=honoured)
    assert (genome.visual_world, genome.thumbnail_family, genome.visual_motion_profile) == (
        "snowy_cabin_desk", "cozy_retreat_desk", "subtle_loop")


def test_a_brief_outside_the_template_or_recent_is_refused_with_a_note() -> None:
    directive = _focus({"subgenre": "minimal_pulse"})
    honoured, concept, notes = resolve_direction(
        directive, {"visual_world": "tokyo_cyberpunk", "thumbnail_family": "monumental_minimal",
                    "visual_motion_profile": "slow_parallax", "concept": "{mood} at www.x.com"},
        recent_visual_worlds=(),
        recent_packaging={"thumbnail_family": ("cozy_retreat_desk", "electric_city_night",
                                               "monumental_minimal"),
                          "visual_motion_profile": ("slow_parallax",)})
    assert honoured == {} and concept is None
    assert set(notes) == {
        "direction_refused:visual_world=tokyo_cyberpunk:not_in_template",
        "direction_refused:thumbnail_family=monumental_minimal:recent",
        "direction_refused:visual_motion_profile=slow_parallax:recent",
        "direction_refused:concept"}
    # A recent world is refused too (P6 would refuse the upload).
    assert resolve_direction(directive, {"visual_world": "rainy_night_desk"},
                             recent_visual_worlds=("rainy_night_desk",))[0] == {}
    # Six thumbnail families wait three videos; three motion profiles wait one.
    assert (packaging_gap(6), packaging_gap(3), packaging_gap(1)) == (3, 1, 1)
    assert resolve_direction(directive, None) == ({}, None, ())


def _client() -> TestClient:
    settings = load_experiments_settings(platform=load_settings(env=ENV_WITH_TOKEN),
                                         manual_supply=True)
    factory = sessionmaker(bind=create_experiments_engine(static_pool=True))
    return TestClient(create_app(session_factory=factory, settings=settings))


def _directive() -> dict[str, Any]:
    from plm_contracts.seams.c2 import ProductionDirectivePayload

    from tests.support.seams import directive_fields

    return ProductionDirectivePayload.build(**directive_fields(
        directive_id="dir_direction_001", allocation_type="exploit", quantity=1,
        brief={"use_case": ["study_focus"], "vocal_mode": "instrumental",
               "subgenre": "minimal_pulse"})).to_wire()


def _design(client: TestClient, direction: dict[str, Any] | None) -> dict[str, Any]:
    body: dict[str, Any] = {"directive": _directive()}
    if direction is not None:
        body["direction"] = direction
    made = client.post("/experiments/v1/experiments", json=body, headers=HEADERS)
    assert made.status_code == 200, made.text
    experiment: dict[str, Any] = made.json()["experiment"]
    return experiment


def test_the_api_designs_and_materializes_the_owners_brief() -> None:
    client = _client()
    concept = "Snow on the window while a long build finally compiles"
    exp = _design(client, {"visual_world": "snowy_cabin_desk",
                           "thumbnail_family": "cozy_retreat_desk",
                           "visual_motion_profile": "subtle_loop", "concept": concept})
    assert exp["video_concept"] == concept
    assert "direction_honoured:visual_world=snowy_cabin_desk" in exp["design_notes"]
    exp_id = exp["experiment_id"]
    stored = client.get(f"/experiments/v1/experiments/{exp_id}", headers=HEADERS).json()
    assert stored["video_concept"] == concept
    assert client.post(f"/experiments/v1/experiments/{exp_id}/validate",
                       headers=HEADERS).json()["report"]["passed"] is True
    made = client.post(f"/experiments/v1/experiments/{exp_id}/materialize", headers=HEADERS,
                       json={"treatment_id": exp["treatments"][0]["treatment_id"]})
    assert made.status_code == 200, made.text
    package = made.json()["package"]
    assert package["visual_spec"]["visual_world"] == "snowy_cabin_desk"
    assert package["visual_spec"]["motion_profile"] == "subtle_loop"
    assert package["thumbnail_spec"]["thumbnail_family"] == "cozy_retreat_desk"
    assert package["title_spec"]["formatting_pattern"] == concept


def test_the_api_without_a_brief_designs_as_before() -> None:
    client = _client()
    exp = _design(client, None)
    assert exp["video_concept"] is None
    assert not [n for n in exp["design_notes"] if n.startswith("direction_")]
    refused = _design(_client(), {"visual_world": "tokyo_cyberpunk"})
    assert "direction_refused:visual_world=tokyo_cyberpunk:not_in_template" in refused[
        "design_notes"]
