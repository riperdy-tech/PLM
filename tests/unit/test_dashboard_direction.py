"""The director's video brief, song-prompt enrichment, daily reflection and housekeeping
(variety plan 2026-11-28 §2.1, §2.2, §2.5, §1.7). A fake runner stands in for the
``claude`` CLI; channel memory rows are built directly."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from plm_platform.channel_memory import MemoryWindows, VideoMemory, VideoResults
from plm_platform.clock import FixedClock
from plm_platform.dashboard import direction
from plm_platform.dashboard.actions import ActionRefused
from plm_platform.dashboard.director import (
    BriefBounds,
    Director,
    DirectorUnavailable,
    Reply,
    brief_schema,
    check_brief,
    check_reflection,
    concept_problem,
    direction_of,
    latest_reflection,
    parse_cli_output,
    reflection_for,
    songs_prompt,
)

from tests.unit.test_dashboard_director import (
    NOW,
    FakeRunner,
    _answer,
    _director,
    _log,
    _start_studio,
    _wired,
)

CONCEPT = "A snowed-in cabin desk at dawn where a long report finally comes together"
BRIEF = {"subgenre": "organic_electronic", "reason": "The last two were minimal pulse.",
         "world": "snowy_cabin_desk", "thumbnail_style": "cozy_retreat_desk",
         "motion_profile": "subtle_loop", "concept": CONCEPT,
         "differently": "Warmer acoustic leads after two cold synth videos."}


def _row(n: int, *, state: str = "uploaded", subgenre: str = "minimal_pulse",
         world: str = "rainy_night_desk", thumbnail: str = "monumental_minimal",
         motion: str = "slow_parallax", views: int | None = 100, ctr: float | None = 0.04,
         sound: dict[str, float] | None = None) -> VideoMemory:
    return VideoMemory(
        state=state, brand_id="longform_signal", at=NOW - timedelta(days=n),
        workflow_id=f"wf-{n}", media_package_id=f"mpkg_{n:016x}",
        youtube_video_id=f"yt-{n}" if state == "uploaded" else None, subgenre=subgenre,
        visual_world=world, thumbnail_style=thumbnail, motion_profile=motion,
        concept=f"concept {n}", title=f"Video {n}",
        results=VideoResults(views=views, average_percentage_viewed=12.0,
                             average_view_duration_seconds=600.0, impressions=1000,
                             click_through_rate=ctr) if state == "uploaded" else None,
        sound_fingerprint=None if sound is None else {"mean": sound})


ROWS = (_row(1), _row(2, world="late_night_library", thumbnail="electric_city_night",
                      motion="static_ambient", views=300, ctr=0.06))


# -- the brief's bounds and checks (P3's lists, channel memory's recency) -------------------


def test_bounds_offer_p3s_lists_without_what_the_recent_videos_used() -> None:
    bounds = direction.brief_bounds(ROWS, MemoryWindows(), ["organic_electronic"])
    assert bounds is not None
    allowed = bounds.allowed["organic_electronic"]
    assert "snowy_cabin_desk" in allowed["world"]
    assert not {"rainy_night_desk", "late_night_library"} & set(allowed["world"])
    # six thumbnail families wait three videos, three motion profiles wait one
    assert not {"monumental_minimal", "electric_city_night"} & set(allowed["thumbnail_style"])
    assert "cozy_retreat_desk" in allowed["thumbnail_style"]
    assert "slow_parallax" not in allowed["motion_profile"]
    assert "static_ambient" in allowed["motion_profile"]  # only the last video counts
    schema = brief_schema(["organic_electronic"], bounds)
    assert schema["properties"]["world"]["enum"] == sorted(allowed["world"])
    assert schema["properties"]["subgenre"]["enum"] == ["organic_electronic"]
    assert {"world", "thumbnail_style", "motion_profile", "concept",
            "differently"} <= set(schema["required"])


def test_a_brief_inside_the_bounds_is_kept_whole() -> None:
    bounds = direction.brief_bounds(ROWS, MemoryWindows(), ["organic_electronic"])
    checked = check_brief(BRIEF, ["organic_electronic"], bounds)
    assert checked["refused"] == {}
    assert direction_of(checked) == {"visual_world": "snowy_cabin_desk",
                                     "thumbnail_family": "cozy_retreat_desk",
                                     "visual_motion_profile": "subtle_loop",
                                     "concept": CONCEPT}


def test_a_part_outside_the_bounds_is_left_out_with_a_reason() -> None:
    bounds = BriefBounds(allowed={"organic_electronic": {
        "world": ("snowy_cabin_desk",), "thumbnail_style": ("cozy_retreat_desk",),
        "motion_profile": ("subtle_loop",)}})
    checked = check_brief({**BRIEF, "world": "rainy_night_desk",
                           "concept": "Deep sleep music for meditation and healing"},
                          ["organic_electronic"], bounds)
    assert "world" not in checked and "concept" not in checked
    assert set(checked["refused"]) == {"world", "concept"}
    assert direction_of(checked) == {"thumbnail_family": "cozy_retreat_desk",
                                     "visual_motion_profile": "subtle_loop"}
    with pytest.raises(DirectorUnavailable, match="not_available"):
        check_brief({**BRIEF, "subgenre": "future_garage_focus"}, ["organic_electronic"],
                    bounds)


@pytest.mark.parametrize(("text", "why"), [
    (CONCEPT, None),
    ("Rain on the studio window while the last test suite finally passes", None),
    ("x" * 130, "128"),
    ("Desk.", "short"),
    ("A quiet desk. Then a second sentence here.", "sentence"),
    ("A {mood} desk for the {use_case}", "sentence"),
    ("See www.example.com for the desk at dawn", "URL"),
    ("Binaural 40 Hz beats for a sharper brain at work", "claim"),
    ("A dark melancholic office at midnight with rain", "mood"),
    ("A late desk with soft female vocals over the city", "vocal"),
    ("Lofi jazz beats for a rainy coffee shop morning", "genre"),
    ("A desk at dawn in the style of a famous producer", "artist"),
])
def test_the_concept_is_one_sentence_inside_the_identity(text: str, why: str | None) -> None:
    problem = concept_problem(text)
    if why is None:
        assert problem is None, problem
    else:
        assert problem is not None and why.lower() in problem.lower(), problem


# -- the brief at Start ------------------------------------------------------------------------


def _brief_studio(tmp_path: Path, runner: Any) -> Any:
    studio = _start_studio(tmp_path, runner)
    studio.styles = lambda: {"available": ["minimal_pulse", "organic_electronic"],
                             "recent": [{"subgenre": "minimal_pulse", "at": "2026-11-26"}]}
    studio.memory = lambda: ROWS
    studio.performance = lambda ids: {"yt-2": {"verdict": {
        "latest": {"verdict": "double_down"}, "history": [{"verdict": "double_down"}]},
        "reach": None, "retention": None}}
    return studio


def test_start_shows_claudes_brief_from_channel_memory(tmp_path: Path) -> None:
    runner = FakeRunner(BRIEF)
    studio = _brief_studio(tmp_path, runner)
    brief = studio.start_options()["styles"]["suggestion"]
    assert brief["state"] == "ready" and brief["world"] == "snowy_cabin_desk"
    assert brief["concept"] == CONCEPT and brief["refused"] == {}
    (call,) = runner.calls
    sent = call["prompt"]
    assert "double_down" in sent and "yt-2" in sent and "channel_median" in sent
    assert "late_night_library" in sent  # shown as used lately
    assert call["schema"]["properties"]["world"]["enum"]
    log = [e for e in _log(tmp_path) if e["what"] == "video_brief"]
    assert log[0]["ok"] is True and log[0]["calls"] == 1


def test_the_brief_weighs_style_scores_not_one_videos_click_rate(tmp_path: Path) -> None:
    """Owner, 2026-12-04: Claude picked a style for 8.93% CTR on 56 impressions."""
    runner = FakeRunner(BRIEF)
    studio = _brief_studio(tmp_path, runner)
    styles = studio.styles
    studio.styles = lambda: {**styles(), "performance": {
        "median_wti": 266.3, "measured_videos": 8, "styles": {"minimal_pulse": {
            "ratio": 1.08, "videos": 1, "impressions": 56, "wti": 1411.0,
            "double_down": False}}}}
    studio.start_options()
    (call,) = runner.calls
    assert "style_scores" in call["prompt"] and '"impressions": 56' in call["prompt"]
    assert "never by one video's click-through rate" in call["system"]


def test_the_brief_survives_a_restart(tmp_path: Path) -> None:
    runner = FakeRunner(BRIEF)
    studio = _brief_studio(tmp_path, runner)
    studio.director.cache_path = tmp_path / "director" / "cache.json"
    assert studio.start_options()["styles"]["suggestion"]["state"] == "ready"
    restarted = _director(tmp_path, runner)
    restarted.cache_path = tmp_path / "director" / "cache.json"
    studio.director = restarted
    assert studio.start_options()["styles"]["suggestion"]["world"] == "snowy_cabin_desk"
    assert len(runner.calls) == 1


def test_use_claudes_brief_passes_it_to_the_run(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []

    async def start(provider: str, subgenre: str | None, avoid: tuple[str, ...],
                    length: str, **extra: Any) -> dict[str, Any]:
        calls.append({"subgenre": subgenre, **extra})
        return {"workflow_id": "pipeline.new"}

    studio = _brief_studio(tmp_path, FakeRunner(BRIEF))
    studio.director.cache_path = tmp_path / "director" / "cache.json"
    studio.start = start
    studio.start_options()  # the brief is worked out
    asyncio.run(studio.start_run("flow_music", "organic_electronic", "95m", use_brief=True))
    assert calls[0]["direction"] == direction_of(BRIEF)
    assert studio.director.run_brief("pipeline.new")["concept"] == CONCEPT
    with pytest.raises(ActionRefused, match="brief_style_mismatch"):
        asyncio.run(studio.start_run("flow_music", "minimal_pulse", "95m", use_brief=True))
    asyncio.run(studio.start_run("flow_music", "organic_electronic", "95m"))
    assert "direction" not in calls[-1]  # the owner did not click it


def test_the_owners_theme_is_kept_for_the_run(tmp_path: Path) -> None:
    async def start(*args: Any, **extra: Any) -> dict[str, Any]:
        return {"workflow_id": "pipeline.xmas"}

    studio = _brief_studio(tmp_path, FakeRunner(BRIEF))
    studio.start = start
    asyncio.run(studio.start_run("flow_music", "organic_electronic", "60m",
                                 theme="  Christmas /  year-end "))
    assert studio.director.run_theme("pipeline.xmas") == "Christmas / year-end"
    assert studio.director.run_brief("pipeline.xmas") is None  # not Claude's brief
    with pytest.raises(ActionRefused, match="theme_too_long"):
        asyncio.run(studio.start_run("flow_music", "organic_electronic", "60m", theme="x" * 61))


def test_use_brief_is_refused_while_claude_is_still_thinking(tmp_path: Path) -> None:
    studio = _brief_studio(tmp_path, FakeRunner(BRIEF))
    studio.director.spawn = lambda job: None  # never finishes

    async def start(*args: Any, **extra: Any) -> dict[str, Any]:
        raise AssertionError("must not start")

    studio.start = start
    with pytest.raises(ActionRefused, match="brief_unavailable"):
        asyncio.run(studio.start_run("flow_music", "organic_electronic", "95m",
                                     use_brief=True))


# -- housekeeping (plan §1.7) --------------------------------------------------------------------


def test_the_daily_cap_counts_calls_in_the_log_across_restarts(tmp_path: Path) -> None:
    runner = FakeRunner({"note": "x"})
    first = _director(tmp_path, runner)
    first.daily_cap = 2
    for n in range(2):
        first.suggestion(["minimal_pulse"], f"fp{n}", lambda: {"available": ["minimal_pulse"]})
    assert len(runner.calls) == 2
    again = _director(tmp_path, runner)  # a restarted dashboard reads the log
    again.daily_cap = 2
    assert again.calls_today() == 2
    found = again.suggestion(["minimal_pulse"], "fp3", lambda: {"available": ["minimal_pulse"]})
    assert found is not None and "cap_reached" in str(again._suggestion)
    assert len(runner.calls) == 2
    entry = _log(tmp_path)[-1]
    assert entry["calls"] == 0 and "cap_reached" in entry["fallback"]
    tomorrow = _director(tmp_path, runner)
    tomorrow.clock = FixedClock(NOW + timedelta(days=1))
    tomorrow.daily_cap = 2
    assert tomorrow.calls_today() == 0


def test_tokens_and_cost_are_logged_when_the_cli_reports_them(tmp_path: Path) -> None:
    out = json.dumps({"type": "result", "is_error": False, "structured_output": {"a": 1},
                      "modelUsage": {"claude-sonnet": {}}, "total_cost_usd": 0.0123,
                      "usage": {"input_tokens": 1200, "output_tokens": 300,
                                "cache_read_input_tokens": 50, "service_tier": "standard"}})
    reply = parse_cli_output(out, 0, "")
    assert reply.usage == {"input_tokens": 1200, "output_tokens": 300,
                           "cache_read_input_tokens": 50}
    assert reply.cost_usd == 0.0123

    class Costly(FakeRunner):
        def __call__(self, *args: Any) -> Reply:
            got = super().__call__(*args)
            return Reply(got.answer, got.model, usage={"output_tokens": 9}, cost_usd=0.5)

    runner = Costly({})
    studio, _ = _wired(tmp_path, runner)
    runner.answer = _answer(["trk_1-v1", "trk_1-v2"])
    studio.projects()
    (entry,) = _log(tmp_path)
    assert entry["usage"] == {"output_tokens": 9} and entry["cost_usd"] == 0.5


# -- the song prompts' enrichment (plan §2.2) ---------------------------------------------------


def test_the_song_request_reads_the_brief_sound_findings_notes_and_rules(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = FakeRunner({})
    studio, _ = _wired(tmp_path, runner)
    sound = {"bpm": 84.0, "energy": 0.30, "spectral_centroid_mean": 0.20,
             "onset_density": 2.0, "spectral_flatness_mean": 0.10}
    studio.memory = lambda: (
        _row(1, sound={**sound, "spectral_centroid_mean": 0.30}),
        _row(2, sound=sound), _row(3, sound={**sound, "bpm": 85.0}))
    studio.director.remember_run_brief("wf_1", BRIEF)
    studio._add_note("replace_song", "the second song was too busy", workflow_id="wf_0")
    studio.package = lambda pid: {"media_package_id": pid, "render_report": {
        "album_texture": {"song_contrast": {"song_warnings": [
            {"nearest_title": "Video 9", "similarity": 0.97}]}}}}
    monkeypatch.setattr(direction, "label_rules",
                        lambda: ["two songs with the same pad sound alike"])
    runner.answer = _answer(["trk_1-v1", "trk_1-v2"])
    studio.projects()
    sent = runner.calls[0]["prompt"]
    assert CONCEPT in sent and "snowy_cabin_desk" in sent  # the run's brief
    assert "brighter than the channel's median" in sent  # Video 1's sound
    assert "'Video 9'" in sent and "0.97" in sent  # P6's song contrast
    assert "too busy" in sent  # the owner's note
    assert "same pad" in sent  # the listening labels' rules of thumb
    assert json.loads((tmp_path / "music" / "trk_1.songs.json").read_text(
        encoding="utf-8"))["written_by"] == "claude"  # the checks still apply


def test_without_context_the_song_request_is_as_before() -> None:
    from plm_platform.dashboard.director import Brief

    plain = songs_prompt(Brief(direction={}, songs=[], recent=[]))
    assert "brief" not in plain.lower() and "rules of thumb" not in plain.lower()


def test_label_rules_are_optional() -> None:
    assert direction.label_rules() is None or direction.label_rules()  # never raises


def test_sound_findings_say_in_plain_words_what_stands_out() -> None:
    sound = {"bpm": 90.0, "energy": 0.3, "spectral_centroid_mean": 0.2,
             "onset_density": 2.0, "spectral_flatness_mean": 0.1}
    rows = [_row(1, sound={**sound, "bpm": 110.0}), _row(2, sound=sound),
            _row(3, sound=sound), _row(4, sound={**sound, "bpm": 80.0})]
    found = direction.sound_findings(rows, MemoryWindows())
    assert any("'Video 1' was faster" in f for f in found)
    assert any("sound alike on brightness" in f for f in found)
    assert direction.sound_findings(rows[:1], MemoryWindows()) == []


# -- the daily reflection (plan §2.5) ------------------------------------------------------------

REFLECTION = {"note": "Next videos should keep warm worlds and test brighter thumbnails.",
              "keep": ["late night library world"], "change": ["thumbnail contrast"],
              "evidence": [{"video_id": "yt-2", "metric": "ctr", "value": "6.0%",
                            "vs_median": "+1.0 pt"},
                           {"video_id": "yt-99", "metric": "ctr", "value": "1%",
                            "vs_median": "?"}]}


def _reflecting(tmp_path: Path, runner: Any) -> Any:
    studio = _brief_studio(tmp_path, runner)
    studio.director.reflections_path = tmp_path / "director" / "reflections.jsonl"
    return studio


def test_the_reflection_is_stored_once_a_day_and_shown_on_the_studio_home(
        tmp_path: Path) -> None:
    class Router(FakeRunner):
        def __call__(self, system: str, prompt: str, schema: Any, timeout: float) -> Reply:
            self.answer = REFLECTION if "evidence" in schema["properties"] else BRIEF
            return super().__call__(system, prompt, schema, timeout)

    runner = Router({})
    studio = _reflecting(tmp_path, runner)
    shown = studio.start_options()
    path = tmp_path / "director" / "reflections.jsonl"
    stored = reflection_for(path, NOW.date())
    assert stored is not None and stored["note"].startswith("Next videos should")
    assert [e["video_id"] for e in stored["evidence"]] == ["yt-2"]  # yt-99 was not shown
    assert stored["refused_evidence"] == 1
    assert shown["reflection"]["note"] == stored["note"]
    reflection_call = next(c for c in runner.calls if "evidence" in c["schema"]["properties"])
    assert "channel_median" in reflection_call["prompt"] and "yt-1" in reflection_call["prompt"]
    # The brief reads it (its fingerprint names the reflection's date).
    brief_call = next(c for c in runner.calls if "evidence" not in c["schema"]["properties"])
    assert "thumbnail contrast" in brief_call["prompt"]
    # Once a day: more polls and a restart ask nothing more today.
    studio.start_options()
    studio.director = _director(tmp_path, runner)
    studio.director.reflections_path = path
    studio.start_options()
    assert sum("evidence" in c["schema"]["properties"] for c in runner.calls) == 1
    assert len(path.read_text(encoding="utf-8").splitlines()) == 1
    # The next day, a new one.
    studio.director.clock = FixedClock(NOW + timedelta(days=1))
    studio.start_options()
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2
    newest = latest_reflection(path)
    assert newest is not None
    assert newest["date"] == (NOW + timedelta(days=1)).date().isoformat()


def test_a_reflection_without_evidence_is_refused_and_stored_as_such(tmp_path: Path) -> None:
    with pytest.raises(DirectorUnavailable, match="evidence"):
        check_reflection({**REFLECTION, "evidence": [REFLECTION["evidence"][1]]}, ["yt-2"])
    studio = _reflecting(tmp_path, FakeRunner({**REFLECTION, "evidence": []}))
    studio._reflect_daily()
    stored = reflection_for(studio.director.reflections_path, NOW.date())
    assert stored is not None and stored["note"] is None and "evidence" in stored["reason"]
    assert latest_reflection(studio.director.reflections_path) is None
    assert studio.reflection() is None


def test_a_transient_reflection_failure_stores_nothing_and_is_asked_again(
        tmp_path: Path) -> None:
    runner = FakeRunner(DirectorUnavailable("timeout", "no answer"))
    studio = _reflecting(tmp_path, runner)
    studio.director.retry_seconds = 0
    studio._reflect_daily()
    assert reflection_for(studio.director.reflections_path, NOW.date()) is None
    runner.answer = REFLECTION
    studio._reflect_daily()
    stored = reflection_for(studio.director.reflections_path, NOW.date())
    assert stored is not None and stored["note"]
    assert len(runner.calls) == 2


def test_no_live_video_no_reflection(tmp_path: Path) -> None:
    runner = FakeRunner(REFLECTION)
    studio = _reflecting(tmp_path, runner)
    studio.memory = lambda: (_row(1, state="in_flight"),)
    studio._reflect_daily()
    assert runner.calls == []
    assert reflection_for(studio.director.reflections_path, NOW.date()) is None


def test_plm_studio_reflect_prints_todays_reflection(monkeypatch: pytest.MonkeyPatch) -> None:
    from plm_platform.cli import app
    from plm_platform.dashboard import studio as studio_module
    from typer.testing import CliRunner

    entry = {"date": "2026-11-27", **check_reflection(REFLECTION, ["yt-2"])}
    monkeypatch.setattr(studio_module, "reflect_once", lambda: entry)
    result = CliRunner().invoke(app, ["studio", "reflect"])
    assert result.exit_code == 0, result.output
    assert "Next videos should" in result.output and "evidence: yt-2 ctr" in result.output
    monkeypatch.setattr(studio_module, "reflect_once", lambda: None)
    assert CliRunner().invoke(app, ["studio", "reflect"]).exit_code == 1


def test_reflect_once_reads_channel_memory_from_the_database(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import plm_platform.config
    import plm_platform.db
    from plm_platform.dashboard import studio as studio_module

    from tests.support.channel_memory_db import create_memory_engine, seed_upload

    engine = create_memory_engine()
    with engine.begin() as conn:
        seed_upload(conn, 1, brand_id="longform_signal", views=40)
        seed_upload(conn, 2, brand_id="longform_signal", views=90)
    runner = FakeRunner({**REFLECTION, "evidence": [
        {"video_id": "yt-2", "metric": "views", "value": "90", "vs_median": "+25"}]})
    director = _director(tmp_path, runner)
    director.reflections_path = tmp_path / "reflections.jsonl"
    monkeypatch.setattr(plm_platform.config, "load_settings", lambda **kwargs: None)
    monkeypatch.setattr(plm_platform.db, "build_engine", lambda settings: engine)
    monkeypatch.setattr(studio_module, "director_from_env", lambda **kwargs: director)
    monkeypatch.setenv("PLM_STUDIO_NOTES_FILE", str(tmp_path / "notes.json"))
    monkeypatch.delenv("PLM_STUDIO_BRAND_ID", raising=False)
    entry = studio_module.reflect_once(dotenv_path=tmp_path / "none.env",
                                       clock=FixedClock(NOW))
    assert entry is not None and entry["evidence"][0]["video_id"] == "yt-2"
    sent = runner.calls[0]["prompt"]
    assert "yt-1" in sent and '"views": 65.0' in sent  # the channel's own median


def test_reflect_now_runs_once_for_the_cli(tmp_path: Path) -> None:
    runner = FakeRunner(REFLECTION)
    director: Director = _director(tmp_path, runner)
    director.reflections_path = tmp_path / "reflections.jsonl"
    context = direction.reflection_context(ROWS, {}, MemoryWindows())
    assert context is not None and context["channel_median"]["views"] == 200.0
    first = director.reflect_now(lambda: context)
    second = director.reflect_now(lambda: context)
    assert first == second and first is not None and len(runner.calls) == 1
    assert datetime.fromisoformat(first["at"]).tzinfo == UTC
