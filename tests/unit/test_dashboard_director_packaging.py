"""Claude's titles A/B/C and first two description lines at the review (variety plan
2026-11-28 §2.3).

A fake runner stands in for the ``claude`` CLI. Every title is checked by code (length,
genre and use words, no hook, artist or clickbait words) and by P6's own title check
(:func:`media_factory.playlist.variation.title_conflicts` over channel memory); only the
description's first two lines are ever replaced. The answer is stored once per package
and the owner picks a choice through the review's existing text edit.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from plm_platform.channel_memory import VideoMemory, VideoResults
from plm_platform.dashboard.director import DirectorUnavailable
from plm_platform.dashboard.director_packaging import (
    line_problem,
    title_problem,
    with_lines,
)

from tests.unit.test_dashboard_director import FakeRunner, _director, _log, _Store
from tests.unit.test_dashboard_studio import PKG, _studio

REVIEW_HOLD = {"case_id": "case_review", "reason_code": "PUBLISH_APPROVAL_AWAITED",
               "pipeline": {"run_state": "HELD", "workflow_id": "wf_1"},
               "details": {"media_package_ids": [PKG]}}
GENRE = "Downtempo Synth"  # P6's genre of downtempo_synth (the _Store run's style)
RECENT = "Downtempo Synth Focus Music for Studying & Reading"
TAIL = ["", "Tracklist:", "00:00 - T0", "01:00 - T1", "02:00 - T2", "",
        "Made with AI music tools.", "#focusmusic #deepwork"]
DESCRIPTION = "\n".join(["Desk by a Rainy Window at Night: 2 hours of calm downtempo synth.",
                         "No lyrics and no vocals, a soft steady pulse.", *TAIL])
GOOD = ["Downtempo Synth for Deep Focus · Calm Evening Study Session",
        "Focus Music for Writing — Downtempo Synth with Warm Analog Pads",
        "Deep Work Session: Downtempo Synth Grooves for Reading"]
LINES = ["Warm downtempo synth for two hours of deep work at a rainy desk after dark.",
         "Soft analog pads and a gentle pulse for coding, reading and writing, no vocals."]
OLD = VideoMemory(
    state="uploaded", brand_id="longform_signal", at=datetime(2026, 11, 20, tzinfo=UTC),
    workflow_id="wf_old", media_package_id="mpkg_0000000000000001",
    release_manifest_id="rm_0", youtube_video_id="vid_old", subgenre="minimal_pulse",
    title=RECENT, titles=(RECENT,), thumbnail_style="cinematic_workspace_vista",
    visual_world="late_night_library",
    variation={"titles": [RECENT], "published_title": RECENT, "concept": "old"},
    results=VideoResults(views=420, click_through_rate=0.031, impressions=9000))


def _answer(titles: list[str] | None = None, lines: list[str] | None = None) -> dict[str, Any]:
    return {"titles": titles or GOOD, "description_lines": lines or LINES,
            "review": "Three formats, none like the last video's length-first title."}


def _package(status: str = "ready_for_publish", description: str = DESCRIPTION) -> Any:
    def package(package_id: str) -> dict[str, Any]:
        return {"status": status, "release_manifest_id": "rm_1",
                "metadata_candidates": [{"title": "Deep Work Music | Downtempo Synth for "
                                                  "Coding & Reading",
                                         "description": description, "tags": ["focus"]}],
                "thumbnails": [{"id": "art_a"}],
                "chapters": [{"song_id": f"cand_{n}", "title": f"T{n}",
                              "timestamp_str": f"0{n}:00"} for n in range(3)],
                "video_duration_seconds": 7200.0,
                "render_report": {"variation": {
                    "concept": "Downtempo synth for night coding",
                    "visual_world": "rainy_night_desk",
                    "titles": ["Deep Work Music | Downtempo Synth for Coding & Reading"]}}}
    return package


def _wired(tmp_path: Path, runner: Any, **package: Any) -> Any:
    studio, _ = _studio(tmp_path, [REVIEW_HOLD], status="ready_for_publish")
    studio.package = _package(**package)
    studio.store = _Store()
    studio.memory = lambda: (OLD,)
    studio.performance = lambda ids: {"vid_old": {"verdict": {"latest": {
        "verdict": "packaging", "ctr_pct": 3.1}}}}
    (tmp_path / "studio-notes.json").write_text(json.dumps([
        {"at": "2026-11-21T10:00:00+00:00", "kind": "edit_text", "note": "shorter titles",
         "workflow_id": "wf_old"},
        {"at": "2026-11-27T10:00:00+00:00", "kind": "new_art", "note": "less blue",
         "workflow_id": "wf_1", "media_package_id": PKG}]), encoding="utf-8")
    studio.director = _director(tmp_path, runner)
    return studio


def _choices(studio: Any) -> dict[str, Any]:
    (review,) = studio.overview()["reviews"]
    (pkg,) = review["packages"]
    found: dict[str, Any] = pkg["director"]
    return found


def _stored(tmp_path: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(
        (tmp_path / "director" / "packaging" / f"{PKG}.json").read_text(encoding="utf-8"))
    return loaded


# -- the checks ---------------------------------------------------------------------------


def _no_conflict(title: str) -> list[str]:
    return []


@pytest.mark.parametrize("title", GOOD)
def test_a_title_that_keeps_the_rules_is_accepted(title: str) -> None:
    assert title_problem(title, genre=GENRE, conflicts=_no_conflict) is None


@pytest.mark.parametrize(("title", "why"), [
    ("x" * 101, "100"),
    ("Focus Music for Studying with Warm Pads", "genre"),
    ("Downtempo Synth with Warm Analog Pads at Night", "use"),
    ("Rainy Night in Seoul | Downtempo Synth for Studying", "open"),
    ("Downtempo Synth for Studying | Official Mix", "official"),
    ("Downtempo Synth for Studying | Full Album", "full album"),
    ("Lofi Downtempo Synth for Studying", "lo-fi"),
    ("The Best Downtempo Synth Ever for Studying", "clickbait"),
    ("Downtempo Synth for Studying!", "clickbait"),
    ("40 Hz Downtempo Synth for ADHD Focus", "claim"),
    ("Downtempo Synth for Sleep and Studying", "claim"),
    ("Downtempo Synth for Studying in the style of Tycho", "artist"),
    ("Downtempo Synth for Studying at www.example.com", "url"),
    ("Downtempo Synth for Studying <live>", "<"),
    # owner 2026-12-14: the widest audience; viewers see the length already
    ("Downtempo Synth Focus Music | 2 Hours for Studying", "length"),
    ("Downtempo Synth for Deep Work | 48 Minutes", "length"),
    ("Downtempo Synth for Studying, No Lyrics", "feature"),
    ("Downtempo Synth for Deep Focus · Instrumental Only", "feature"),
    ("Downtempo Synth for Coding & Reading", "narrow"),
    ("Night Shift Focus | Downtempo Synth for Work", "narrow"),
])
def test_a_title_that_breaks_a_rule_is_refused(title: str, why: str) -> None:
    problem = title_problem(title, genre=GENRE, conflicts=_no_conflict)
    assert problem is not None and why.lower() in problem.lower(), problem


def test_one_title_may_open_with_a_short_focus_hook() -> None:
    """Outside review 2026-12-18: one of the three Test & Compare titles may lead with a
    short hook for Browse and Suggested reach; the function and genre still follow."""
    hook = "Lock In — Downtempo Synth Music for Work & Study"
    assert title_problem(hook, genre=GENRE, conflicts=_no_conflict, hook_ok=True) is None
    assert "open" in str(title_problem(hook, genre=GENRE, conflicts=_no_conflict))
    long_hook = "When the Rain Finally Stops Falling — Downtempo Synth for Work"
    assert "4 words" in str(title_problem(long_hook, genre=GENRE, conflicts=_no_conflict,
                                          hook_ok=True))


def test_only_the_first_hook_title_of_claudes_three_is_offered(tmp_path: Path) -> None:
    hooks = ["Lock In — Downtempo Synth Music for Work & Study",
             "No Distractions — Downtempo Synth for Reading & Focus", GOOD[2]]
    shown = _choices(_wired(tmp_path, FakeRunner(_answer(hooks))))
    assert shown["titles"] == [hooks[0], GOOD[2]]
    assert "open" in shown["refused"]["B"]


def test_the_owners_theme_reaches_the_title_request(tmp_path: Path) -> None:
    """Owner 2026-12-21: a Christmas / year-end video; one title says Christmas, two say
    Winter, so Test & Compare shows which works."""
    runner = FakeRunner(_answer())
    studio = _wired(tmp_path, runner)
    studio.director.remember_run_theme("wf_1", "Christmas / year-end")
    _choices(studio)
    (call,) = runner.calls
    assert "The owner's theme for this video: \"Christmas / year-end\"" in call["prompt"]
    assert "exactly one title names it" in call["system"]


def test_without_a_theme_the_title_request_names_none(tmp_path: Path) -> None:
    runner = FakeRunner(_answer())
    _choices(_wired(tmp_path, runner))
    assert "owner's theme" not in runner.calls[0]["prompt"]


def test_piano_and_synth_matches_its_genre_written_with_and() -> None:
    assert title_problem("Piano and Synth Music for Deep Focus", genre="Piano & Synth",
                         conflicts=_no_conflict) is None


def test_p6s_title_check_decides_on_history() -> None:
    problem = title_problem(GOOD[0], genre=GENRE,
                            conflicts=lambda t: [f"the title {t!r} repeats the format"])
    assert problem is not None and "repeats the format" in problem


@pytest.mark.parametrize(("line", "why"), [
    (LINES[0], None),
    ("", "empty"),
    ("x" * 251, "250"),
    ("00:00 - first song", "timestamp"),
    ("Tracklist below", "tracklist"),
    ("Listen at https://example.com", "url"),
    ("Great focus music #focus", "hashtag"),
    ("Binaural beats for memory", "claim"),
    ("Music like Tycho for work", "artist"),
])
def test_a_description_line_is_checked(line: str, why: str | None) -> None:
    problem = line_problem(line)
    if why is None:
        assert problem is None, problem
    else:
        assert problem is not None and why.lower() in problem.lower(), problem


def test_only_the_first_two_description_lines_are_replaced() -> None:
    replaced = with_lines(DESCRIPTION, LINES)
    assert replaced.split("\n")[:2] == LINES
    assert replaced.split("\n")[2:] == TAIL  # tracklist, chapters and AI notice untouched


# -- the Studio ---------------------------------------------------------------------------


def test_claude_offers_three_titles_and_two_lines_once_per_package(tmp_path: Path) -> None:
    runner = FakeRunner(_answer())
    studio = _wired(tmp_path, runner)
    (tmp_path / "art" / PKG / "job.json").unlink()  # fallback to visual_world without art job

    shown = _choices(studio)

    (call,) = runner.calls
    sent = call["prompt"]
    assert GENRE in sent and "Downtempo synth for night coding" in sent  # genre, concept
    assert "rainy_night_desk" in sent or "Rainy Window" in sent  # the world
    assert RECENT in sent and "3.1" in sent and "packaging" in sent  # history, CTR, verdict
    assert "shorter titles" in sent and "less blue" in sent  # the owner's notes
    assert "Tracklist:" not in sent and "No lyrics and no vocals" in sent  # lines 1-2 only
    assert shown["state"] == "ready" and shown["written_by"] == "claude"
    assert shown["titles"] == GOOD
    assert shown["description_lines"] == LINES
    assert shown["description"] == with_lines(DESCRIPTION, LINES)
    record = _stored(tmp_path)
    assert record["model"] == "claude-test-model" and record["template"]["titles"]
    assert record["template"]["description_lines"] == DESCRIPTION.split("\n")[:2]

    # Stored once: another poll, or a restarted dashboard, asks Claude nothing.
    _choices(studio)
    studio.director = _director(tmp_path, runner)
    assert _choices(studio)["titles"] == GOOD
    assert len(runner.calls) == 1
    (entry,) = _log(tmp_path)
    assert entry["what"] == "packaging" and entry["ok"] and entry["accepted"] == 3


def test_a_title_in_a_recent_videos_format_is_refused_by_p6s_check(tmp_path: Path) -> None:
    same_format = "Downtempo Synth Focus Music for Writing & Working"
    runner = FakeRunner(_answer([GOOD[0], same_format, GOOD[2]]))
    studio = _wired(tmp_path, runner)
    shown = _choices(studio)
    assert shown["titles"] == [GOOD[0], GOOD[2]]
    assert "format" in shown["refused"]["B"]


def test_two_titles_alike_each_other_keep_only_the_first(tmp_path: Path) -> None:
    runner = FakeRunner(_answer([GOOD[0], GOOD[0].replace("Study", "Work"), GOOD[2]]))
    shown = _choices(_wired(tmp_path, runner))
    assert shown["titles"] == [GOOD[0], GOOD[2]] and "B" in shown["refused"]


def test_bad_description_lines_keep_p6s_lines(tmp_path: Path) -> None:
    runner = FakeRunner(_answer(lines=[LINES[0], "00:00 - the first song"]))
    shown = _choices(_wired(tmp_path, runner))
    assert shown["titles"] == GOOD
    assert shown["description_lines"] is None and "timestamp" in shown["lines_refused"]
    assert shown["description"] is None


@pytest.mark.parametrize("failure", [
    DirectorUnavailable("invalid_json", "not JSON"),
    {"titles": "not a list", "description_lines": [], "review": ""},
])
def test_when_claude_fails_p6s_titles_stay_and_nothing_is_offered(tmp_path: Path,
                                                                  failure: Any) -> None:
    runner = FakeRunner(failure)
    studio = _wired(tmp_path, runner)
    shown = _choices(studio)
    assert shown["written_by"] == "template" and shown["titles"] == [] and shown["reason"]
    assert shown["description_lines"] is None
    _choices(studio)
    assert len(runner.calls) == 1  # stored: not asked again
    (entry,) = _log(tmp_path)
    assert entry["ok"] is False and entry["fallback"]


def test_the_review_never_waits_for_claude(tmp_path: Path) -> None:
    jobs: list[Any] = []
    studio = _wired(tmp_path, FakeRunner(_answer()))
    studio.director.spawn = jobs.append
    assert _choices(studio) == {"state": "thinking"}
    jobs[0]()
    assert _choices(studio)["titles"] == GOOD


def test_a_package_not_in_review_is_not_asked(tmp_path: Path) -> None:
    runner = FakeRunner(_answer())
    studio = _wired(tmp_path, runner, status="awaiting_thumbnail_art")
    assert _choices(studio) is None
    assert runner.calls == []


def test_the_owners_pick_goes_through_p6s_edit(tmp_path: Path) -> None:
    runner = FakeRunner(_answer())
    studio = _wired(tmp_path, runner)
    edits: list[tuple[str, dict[str, Any]]] = []

    def edit(package_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        edits.append((package_id, changes))
        return {}

    studio.edit = edit
    shown = _choices(studio)
    edits.clear()  # Claude's lines went in by themselves (the next test)
    studio.edit_text("case_review", PKG, title=shown["titles"][1], description=None,
                     tags=None, note="Claude's title B chosen")
    studio.edit_text("case_review", PKG, title=None, description=shown["description"],
                     tags=None, note="Claude's description lines chosen")
    assert edits[0] == (PKG, {"title": GOOD[1], "description": None, "tags": None})
    assert edits[1][1]["description"].split("\n")[2:] == TAIL


def _recording(studio: Any) -> list[tuple[str, dict[str, Any]]]:
    edits: list[tuple[str, dict[str, Any]]] = []

    def edit(package_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        edits.append((package_id, changes))
        return {}

    studio.edit = edit
    return edits


def test_claudes_description_lines_go_in_at_once(tmp_path: Path) -> None:
    """Owner 2026-12-06: the lines were offered but never picked, so every video kept
    P6's template text. Accepted lines now go in through P6's edit; P6's come back as
    the option."""
    studio = _wired(tmp_path, FakeRunner(_answer()))
    edits = _recording(studio)
    shown = _choices(studio)
    assert edits == [(PKG, {"title": None, "description": with_lines(DESCRIPTION, LINES),
                            "tags": None})]
    assert shown["lines_applied"] is True and shown["lines_not_applied"] is None
    assert shown["template_lines"] == DESCRIPTION.split("\n")[:2]
    assert shown["template_description"] == DESCRIPTION
    notes = json.loads((tmp_path / "studio-notes.json").read_text(encoding="utf-8"))
    assert any("Claude's description lines put in" in n["note"] for n in notes)
    _choices(studio)
    assert len(edits) == 1  # stored once: never put in again


def test_an_owner_edit_first_keeps_the_owners_description(tmp_path: Path) -> None:
    jobs: list[Any] = []
    studio = _wired(tmp_path, FakeRunner(_answer()))
    studio.director.spawn = jobs.append
    edits = _recording(studio)
    assert _choices(studio) == {"state": "thinking"}
    studio.package = _package(description="\n".join(["The owner's own line.", "Another.",
                                                     *TAIL]))
    jobs[0]()
    shown = _choices(studio)
    assert edits == []
    assert shown["lines_applied"] is False
    assert shown["lines_not_applied"] == "the description was changed first"
    assert shown["description_lines"] == LINES  # still offered as a choice


def test_a_refused_edit_leaves_the_lines_as_a_choice(tmp_path: Path) -> None:
    studio = _wired(tmp_path, FakeRunner(_answer()))

    def refuse(package_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        raise ValueError("description_invalid")

    studio.edit = refuse
    shown = _choices(studio)
    assert shown["lines_applied"] is False
    assert "description_invalid" in shown["lines_not_applied"]
    assert shown["description"] == with_lines(DESCRIPTION, LINES)


# -- the thumbnail director's brief (§2.4) ---------------------------------------------------


def test_the_thumbnail_brief_reads_channel_memory_and_new_art_notes(tmp_path: Path) -> None:
    from tests.unit.test_dashboard_director import _art_answer, _art_wired

    runner = FakeRunner(_art_answer())
    studio, art = _art_wired(tmp_path, runner)
    studio.memory = lambda: (OLD,)
    (tmp_path / "studio-notes.json").write_text(json.dumps([
        {"at": "2026-11-21T10:00:00+00:00", "kind": "new_art", "note": "no more libraries",
         "workflow_id": "wf_old", "media_package_id": OLD.media_package_id},
        {"at": "2026-11-27T10:00:00+00:00", "kind": "new_art", "note": "less blue, warmer",
         "workflow_id": "wf_1", "media_package_id": PKG}]), encoding="utf-8")

    studio.projects()

    (call,) = runner.calls
    sent = call["prompt"]
    assert "cinematic_workspace_vista" in sent and RECENT in sent  # the last thumbnails
    assert "late_night_library" in sent and "3.1" in sent  # world and CTR
    assert "less blue, warmer" in sent and "no more libraries" in sent  # new-art notes
    job = json.loads((art / PKG / "job.json").read_text(encoding="utf-8"))
    assert job["written_by"] == "claude"  # the thumbnail director's checks still decide
    assert [v["written_by"] for v in job["variants"]] == ["claude"] * 3


def test_a_transient_failure_is_asked_again_later(tmp_path: Path) -> None:
    """Variety plan 1.7: a timeout or usage limit is not stored; a later pass asks again."""
    runner = FakeRunner(DirectorUnavailable("timeout", "no answer in 180 s"))
    studio = _wired(tmp_path, runner)
    _choices(studio)
    assert len(runner.calls) == 1
    _choices(studio)
    assert len(runner.calls) == 1  # not before the retry delay
    studio.director.retry_seconds = 0.0
    studio.director._retry_later("packaging:" + PKG)
    runner.answer = _answer()
    _choices(studio)
    assert len(runner.calls) == 2
    assert _choices(studio)["titles"] == GOOD


def test_chosen_picture_from_pick_txt_replaces_stale_visual_world_in_brief(tmp_path: Path) -> None:
    runner = FakeRunner(_answer())
    studio = _wired(tmp_path, runner)
    art_dir = tmp_path / "art" / PKG
    (art_dir / "job.json").write_text(json.dumps({
        "media_package_id": PKG,
        "title": "Future Garage Focus Music for Writing & Learning",
        "guide_version": "2026-12-18",
        "variants": [
            {"variant_key": "art_a", "style_id": "electric_city_night",
             "text": "CHRISTMAS FOCUS", "prompt": "Penthouse overlooking a snowy skyline"},
            {"variant_key": "art_b", "style_id": "desk_instrument_still_life",
             "text": "HOLIDAY FOCUS", "prompt": "Macro analog synth with warm bokeh"},
            {"variant_key": "art_c", "style_id": "monumental_minimal",
             "text": "WINTER FOCUS",
             "prompt": "Soaring glass winter conservatory with a towering illuminated evergreen"},
        ]}), encoding="utf-8")
    (art_dir / "pick.txt").write_text("C", encoding="utf-8")
    _choices(studio)

    (call,) = runner.calls
    sent = call["prompt"]
    system = call["system"]
    video_line = next(line for line in sent.splitlines() if line.startswith("Video: "))
    assert "chosen_picture" in video_line
    assert "WINTER FOCUS" in video_line
    assert "monumental_minimal" in video_line
    assert "Soaring glass winter conservatory" in video_line
    assert "rainy_night_desk" not in video_line
    assert "Desk by a Rainy Window at Night" not in video_line
    assert "chosen_picture" in system
    assert "Writing & Learning" in system
    assert "Deep Focus" in system


def test_chosen_picture_defaults_to_a_when_pick_txt_is_missing(tmp_path: Path) -> None:
    runner = FakeRunner(_answer())
    studio = _wired(tmp_path, runner)
    art_dir = tmp_path / "art" / PKG
    (art_dir / "job.json").write_text(json.dumps({
        "media_package_id": PKG,
        "title": "T",
        "guide_version": "2026-12-18",
        "variants": [
            {"variant_key": "art_a", "style_id": "electric_city_night",
             "text": "CHRISTMAS FOCUS", "prompt": "Penthouse overlooking a snowy skyline"},
            {"variant_key": "art_b", "style_id": "desk_instrument_still_life",
             "text": "HOLIDAY FOCUS", "prompt": "Macro analog synth with warm bokeh"},
        ]}), encoding="utf-8")
    pick_file = art_dir / "pick.txt"
    if pick_file.exists():
        pick_file.unlink()
    _choices(studio)

    video_line = next(
        line for line in runner.calls[0]["prompt"].splitlines() if line.startswith("Video: "))
    video = json.loads(video_line.removeprefix("Video: "))
    assert video["chosen_picture"]["letter"] == "A"
    assert video["chosen_picture"]["scene_prompt"] == "Penthouse overlooking a snowy skyline"
    assert "visual_world" not in video
    assert "scene" not in video
