"""Owner 2026-12-21: the picture prompts come with the song prompts at the start of a
project, so the owner makes the pictures while the songs are made; they move into the
package's folder when P6 asks for the pictures."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from plm_platform.dashboard.early_art import (
    WINTER_SCENE,
    adopt,
    adopted_into,
    early_id,
    write_early_job,
)

from tests.unit.test_dashboard_director import (
    PKG,
    SCENE,
    FakeRunner,
    _art_answer,
    _director,
    _p6_job,
    _Store,
    _studio,
)

EXP = "exp_0123456789abcdef"
EARLY = f"early_{EXP}"
SONGS = {"case_id": "case_songs", "reason_code": "MANUAL_AUDIO_AWAITED",
         "pipeline": {"run_state": "HELD", "workflow_id": "wf_1"}}
ART = {"case_id": "case_art", "reason_code": "THUMBNAIL_ART_AWAITED",
       "pipeline": {"run_state": "HELD", "workflow_id": "wf_1"},
       "details": {"media_package_ids": [PKG]}}


class _EarlyStore(_Store):
    def __init__(self) -> None:
        super().__init__()
        self.runs_list[1].update(experiment_id=EXP, visual_world="snowy_cabin_desk",
                                 thumbnail_family="cozy_retreat_desk")


def _festive() -> dict[str, Any]:
    answer = _art_answer()
    for picture in answer["pictures"]:
        picture["scene"] += ", snow drifting past the window and warm string lights"
    return answer


def _wired(tmp_path: Path, runner: Any, holds: list[dict[str, Any]]) -> Any:
    studio, _ = _studio(tmp_path, holds)
    (tmp_path / "art" / PKG / "job.json").unlink()  # P6 has not asked for pictures yet
    studio.store = _EarlyStore()
    studio.director = _director(tmp_path, runner)
    return studio


def test_an_early_job_is_only_for_a_real_experiment_id() -> None:
    assert early_id(EXP) == EARLY
    assert early_id("exp_1") is None and early_id(None) is None and early_id("../x") is None


def test_a_winter_theme_reaches_the_template_prompts(tmp_path: Path) -> None:
    folder = write_early_job(tmp_path, EARLY, title="T", thumbnail_family=None,
                             visual_world="rainy_night_desk", theme="Christmas / year-end")
    job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    assert len(job["variants"]) == 3
    assert all(v["prompt"].endswith(WINTER_SCENE) for v in job["variants"])
    plain = write_early_job(tmp_path / "plain", EARLY, title="T", thumbnail_family=None,
                            visual_world="rainy_night_desk")
    assert WINTER_SCENE not in (plain / "PROMPTS.md").read_text(encoding="utf-8")


def test_the_songs_step_brings_the_picture_prompts_with_the_theme(tmp_path: Path) -> None:
    runner = FakeRunner(_festive())
    studio = _wired(tmp_path, runner, [SONGS])
    studio.director.remember_run_theme("wf_1", "Christmas / year-end")

    page = studio.project(2)  # wf_1, waiting for its songs

    (art,) = page["art"]
    assert art["early"] is True and art["media_package_id"] == EARLY
    assert art["director"]["written_by"] == "claude"  # Claude wrote them at once
    assert art["variants"][0]["prompt"].startswith(SCENE)
    (call,) = runner.calls
    assert '"owner_theme": "Christmas / year-end"' in call["prompt"]
    assert "snowy_cabin_desk" in call["prompt"]
    # The owner can save a picture into it before any package exists.
    assert studio.save_art(EARLY, "A", _png())["saved"] == "A.png"


def test_the_early_pictures_move_into_the_package_when_p6_asks(tmp_path: Path) -> None:
    runner = FakeRunner(_art_answer())
    holds = [SONGS]
    studio = _wired(tmp_path, runner, holds)
    studio.project(2)
    for letter in "ABC":
        studio.save_art(EARLY, letter, _png())
    (tmp_path / "art" / EARLY / "pick.txt").write_text("B", encoding="utf-8")

    holds[:] = [ART]  # P6 built the playlist and wrote its own job
    _p6_job(tmp_path / "art", PKG)
    studio.store.packages = lambda experiment_id: (
        [{"media_package_id": PKG, "status": "awaiting_thumbnail_art"}]
        if experiment_id == EXP else [])
    page = studio.project(2)

    folder = tmp_path / "art" / PKG
    job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    assert job["media_package_id"] == PKG and job["from_early"] == EARLY
    assert job["written_by"] == "claude" and job["title"].startswith("Focus video")
    assert sorted(p.name for p in folder.glob("?.png")) == ["A.png", "B.png", "C.png"]
    assert (folder / "pick.txt").read_text(encoding="utf-8") == "B"
    assert (folder / "p6-job.json").is_file()  # P6's own prompts kept
    assert adopted_into(tmp_path / "art" / EARLY) == PKG
    assert [a["media_package_id"] for a in page["art"]] == [PKG]
    assert all(v["saved"] for v in page["art"][0]["variants"])
    assert any("made at the start" in e["text"] for e in page["log"])
    assert len(runner.calls) == 1  # the package's prompts are not asked for again


def test_nothing_moves_into_a_folder_that_already_has_pictures(tmp_path: Path) -> None:
    early, package = tmp_path / EARLY, tmp_path / PKG
    write_early_job(tmp_path, EARLY, title="T", thumbnail_family=None, visual_world="")
    _p6_job(tmp_path, PKG)
    (package / "A.png").write_bytes(_png())
    assert adopt(early, package, PKG) is False
    (package / "A.png").unlink()
    assert adopt(early, package, PKG) is True
    assert adopt(early, package, PKG) is False  # once


def _png() -> bytes:
    from io import BytesIO

    from PIL import Image

    out = BytesIO()
    Image.new("RGB", (64, 36), (200, 120, 40)).save(out, format="PNG")
    return out.getvalue()
