"""The Claude director (owner 2026-11-27): Claude writes each song's Styles text and
suggests the next sub-style; the code checks every text before it is used.

A fake runner stands in for the ``claude`` CLI (no real Claude call in tests). The song
sheets and their ``songs.json`` are written by P4's own Suno adapter, so the director is
proven against the format P4 writes and re-renders.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from plm_platform.clock import FixedClock
from plm_platform.dashboard.director import (
    PHRASES_MAX,
    Director,
    DirectorUnavailable,
    Facts,
    Reply,
    Song,
    album_variety_problems,
    art_job_open,
    art_problem,
    claude_argv,
    director_from_env,
    exclude_problem,
    exclude_text,
    lyrics_problem,
    parse_cli_output,
    playlist_blueprint,
    seasonal_sounds,
    styles_problem,
    waiting_songs,
)

from tests.unit.test_dashboard_studio import PKG, _studio

NOW = datetime(2026, 11, 27, 9, tzinfo=UTC)
FACTS = Facts(bpm=84, key="D minor", moods=("focused", "calm"), seconds=180,
              instrumental=True)
GOOD = ("deep future garage, focused calm, 84 BPM, D minor, soft half-time drums, round "
        "sub bass, warm pads, soft analog pluck, warm tape hiss, instrumental")


# -- the checks ------------------------------------------------------------------------------


@pytest.mark.parametrize(("text", "box"), [
    (GOOD, "Styles"),
    ("minimal dub electronica, hopeful and uplifting, 84bpm, rolling sub bass, instrumental",
     "Styles"),
    ("warm pads, no catchy melody, never a soaring lead, steady muted kick, instrumental.",
     "Styles"),
    # Flow Music's Prompt box (an older run) may still say "no vocals" in plain words
    ("Instrumental only, no vocals, about 180 seconds long. deep pads, focus music.",
     "Prompt"),
    ("instrumental, without vocals, focus music, glassy arpeggios, no vocals or lyrics",
     "Prompt"),
])
def test_a_text_that_keeps_the_facts_is_accepted(text: str, box: str) -> None:
    assert styles_problem(text, FACTS, box=box) is None


@pytest.mark.parametrize(("text", "why"), [
    ("soft piano, 84 BPM", "instrumental"),
    ("airy female vocals in the chorus, instrumental", "vocal"),
    ("a rap verse over pads, instrumental", "vocal"),
    ("distant choir swells, instrumental", "vocal"),
    ("sung hook, instrumental", "vocal"),
    ("dark mood, heavy pads, instrumental", "mood"),
    ("melancholic piano, instrumental", "mood"),
    ("90 BPM groove, instrumental", "BPM"),
    ("key of E minor, instrumental", "key"),
    ("about 240 seconds long, instrumental", "length"),
    ("soft pads, " * 100 + "instrumental", "1000"),
    ("soft pads, " * 30 + "instrumental", "300"),
    ("see https://example.com for the sound, instrumental", "URL"),
    ("in the style of a famous producer, instrumental", "artist"),
    ("sounds like Burial, instrumental", "artist"),
    ("like Tycho with warm pads, instrumental", "artist"),
    # outside review 2026-12-18: Suno v6 adds what Styles names
    ("warm pads, 84 BPM, instrumental, no vocals", "no vocals"),
    ("warm pads, no drums, instrumental", "no drums"),
    ("downtempo focus music, warm pads, instrumental", "focus music"),
    ("warm pads, background listening, instrumental", "background listening"),
    ("warm pads, nothing that grabs attention, instrumental", "nothing that grabs"),
    ("instrumental, warm pads, soft kick", "end with instrumental"),
    # owner 2026-12-04: a focus track that came back as a song
    ("soft vibraphone lead over the lamp, warm pads, instrumental", "melody"),
    ("cascading pluck arpeggio, warm pads, instrumental", "melody"),
    ("warm pads, melody-first opening, instrumental", "melody"),
    ("warm pads, a catchy hook, instrumental", "melody"),
    ("warm pads, melody: call-and-response fragments, instrumental", "melody"),
])
def test_a_text_that_breaks_a_rule_is_refused(text: str, why: str) -> None:
    problem = styles_problem(text, FACTS)
    assert problem is not None and why.lower() in problem.lower(), problem


def test_a_named_key_is_refused_when_the_spec_names_no_key() -> None:
    open_key = Facts(bpm=84, key=None, moods=("calm",), seconds=180, instrumental=True)
    assert styles_problem("A minor pads, instrumental", open_key) is not None
    assert styles_problem("minor pads, instrumental", open_key) is None


def test_a_text_keeps_to_the_instruments_of_the_videos_templates() -> None:
    """Outside review 2026-12-18: Claude gave one video 27 leads (pan flute, trumpet,
    xylophone...). A text names only instruments some song of the video already has, and
    a template's "soft flute" allows a flute, not a pan flute."""
    templates = ["deep chillstep, calm, soft felt piano, warm pads, instrumental",
                 "deep chillstep, calm, soft flute, warm pads, instrumental"]
    ok = "deep chillstep, calm, 84 BPM, soft felt piano, airy flute, instrumental"
    assert styles_problem(ok, FACTS, templates=templates) is None
    for text, named in (("deep chillstep, soft trumpet, warm pads, instrumental", "trumpet"),
                        ("deep chillstep, pan flute, warm pads, instrumental", "pan flute"),
                        ("deep chillstep, music boxes, warm pads, instrumental", "music box")):
        problem = styles_problem(text, FACTS, templates=templates)
        assert problem is not None and repr(named) in problem, problem
    assert styles_problem("organic downtempo, warm pads, instrumental", FACTS,
                          templates=templates) is None  # "organic" is not an organ


def test_a_template_phrase_with_dark_in_it_may_be_kept_word_for_word() -> None:
    """2026-12-21: P3's future garage writes "dark spacious production"; Claude kept it,
    as told, and 6 of #24's songs were refused as a dark mood."""
    templates = [("deep future garage, focused, warm sub bass, dark spacious production, "
                  "instrumental")]
    kept = "deep future garage, focused, foggy pad, dark spacious production, instrumental"
    assert styles_problem(kept, FACTS, templates=templates) is None
    longer = ("deep future garage, focused, foggy pad, dark spacious production with "
              "wide stereo reverb, instrumental")
    assert styles_problem(longer, FACTS, templates=templates) is None
    reworded = "deep future garage, focused, dark spacious late-night texture, instrumental"
    assert styles_problem(reworded, FACTS, templates=templates) is None  # live 2026-12-21
    for added in ("deep future garage, dark moody pads, instrumental",
                  "deep future garage, dark pads, instrumental"):
        assert "dark" in str(styles_problem(added, FACTS, templates=templates))
    assert "dark" in str(styles_problem(kept, FACTS))  # no template: refused as before


def test_a_winter_theme_puts_christmas_first_with_warm_keys_and_bells() -> None:
    """Owner 2026-12-21 pivot: Christmas-first base cooked in our futuristic chill style:
    theme tag in the first 120 chars, 1 to 2 bell sounds, warm holiday keys allowed."""
    templates = ["deep chillstep, calm, warm pads, round sub bass, instrumental"]
    bells = "christmas ambient electronic, calm, warm pads, celesta, felt piano, instrumental"
    seasonal = seasonal_sounds("Christmas / year-end")
    assert seasonal and seasonal_sounds("winter evening") == seasonal
    assert seasonal_sounds("") == () and seasonal_sounds("rainy city") == ()
    assert styles_problem(bells, FACTS, templates=templates, seasonal=seasonal) is None
    assert "celesta" in str(styles_problem(
        "deep chillstep, calm, warm pads, distant celesta shimmer, instrumental",
        FACTS, templates=templates))  # no theme
    two = "christmas chill, warm pads, celesta, soft glockenspiel, felt piano, instrumental"
    assert styles_problem(two, FACTS, templates=templates, seasonal=seasonal) is None
    three = ("christmas chill, warm pads, celesta, glockenspiel, sleigh bells, "
             "instrumental")
    assert "3 bell sounds" in str(styles_problem(three, FACTS, templates=templates,
                                                 seasonal=seasonal))
    buried = "deep chillstep, calm, warm pads, celesta, instrumental"
    assert "first 120" in str(styles_problem(buried, FACTS, templates=templates,
                                             seasonal=seasonal))
    plain = "christmas chillstep, calm, warm pads, instrumental"
    assert "seasonal sound" in str(styles_problem(plain, FACTS, templates=templates,
                                                   seasonal=seasonal))
    sleigh = "christmas chillstep, calm, warm pads, faint sleigh-bell shimmer, instrumental"
    assert styles_problem(sleigh, FACTS, templates=templates, seasonal=seasonal) is None
    trumpet = "christmas chillstep, warm pads, celesta, soft trumpet, instrumental"
    assert "trumpet" in str(styles_problem(trumpet, FACTS, templates=templates,
                                           seasonal=seasonal))


def test_the_song_request_carries_the_owners_theme(tmp_path: Path) -> None:
    runner = FakeRunner({})
    studio, music = _wired(tmp_path, runner)
    studio.director.remember_run_theme("wf_1", "Christmas / year-end")
    stems = [s.stem for s in waiting_songs([music], ["trk_1"])]
    festive = f"christmas {GOOD}".replace("soft analog pluck", "soft analog pluck, music box")
    festive_2 = f"christmas {GOOD}".replace("soft analog pluck", "soft analog pluck, celesta")
    runner.answer = _answer(stems, [festive, festive_2])
    studio.projects()
    (call,) = runner.calls
    assert "Christmas / year-end" in call["prompt"] and "OWNER THEME" in call["system"]
    record = json.loads((music / "trk_1.songs.json").read_text(encoding="utf-8"))
    assert record["songs"]["v1"]["lines"][1] == festive  # the bell sound is accepted
    assert studio.project(2)["theme"] == "Christmas / year-end"  # wf_1, the second run


def test_gemini_review_of_project_24s_songs_is_kept_in_code() -> None:
    """Chops turn into voices, sleigh bells are percussion on drumless songs, >2 bells
    crowd the pad, a music box in a major key is a lullaby, and Suno ignores light words."""
    seasonal = seasonal_sounds("Christmas, year end")
    minor = FACTS
    major = Facts(bpm=84, key="F major", moods=("focused", "calm"), seconds=180,
                  instrumental=True)
    templates = [("deep future garage, calm, soft bell synth, warm pads, soft amber tape "
                  "hiss, instrumental")]

    def problem(text: str, facts: Facts = minor, **kw: Any) -> str:
        return str(styles_problem(text, facts, templates=templates, seasonal=seasonal, **kw))

    ok = "christmas future garage, calm, warm pads, faint celesta, instrumental"
    assert styles_problem(ok, minor, templates=templates, seasonal=seasonal) is None
    assert "chops" in problem("christmas future garage, calm, faint celesta, soft pitched "
                              "synth chops, instrumental")
    assert "percussion" in problem("christmas future garage, calm, faint sleigh-bell shimmer, "
                                   "warm pads, instrumental", drumless=True)
    assert styles_problem("christmas future garage, calm, faint sleigh bells, warm pads, "
                          "instrumental", minor, templates=templates, seasonal=seasonal) is None
    assert styles_problem("christmas future garage, calm, filtered pad with a "
                          "music-box chime, instrumental", minor, templates=templates,
                          seasonal=seasonal) is None  # 2 bells allowed now
    assert "3 bell sounds" in problem("christmas future garage, calm, celesta, glockenspiel, "
                                      "soft bell synth, instrumental")
    assert styles_problem("christmas future garage, calm, soft bell synth, warm pads, "
                          "instrumental", minor, templates=templates,
                          seasonal=seasonal) is None  # the template's bell is the one
    assert "lullaby" in problem("christmas future garage, calm, faint music box, warm pads, "
                                "instrumental", major)
    assert "music box" not in problem("christmas future garage, calm, faint music box, warm "
                                      "pads, instrumental")
    for light in ("glowing", "frosted", "candlelit", "frost-lit"):
        assert repr(light) in problem(f"christmas future garage, calm, faint celesta, {light} "
                                      "pad, instrumental"), light
    assert styles_problem("christmas future garage, calm, faint celesta, soft amber tape hiss, "
                          "instrumental", minor, templates=templates,
                          seasonal=seasonal) is None  # the template's own word


def test_claude_never_sees_synth_chops_in_a_template(tmp_path: Path) -> None:
    """2026-12-21: Claude kept a pre-v12 template's "soft pitched synth chops"."""
    from dataclasses import replace

    from plm_platform.dashboard.director import Brief, songs_prompt

    _, music = _wired(tmp_path, FakeRunner({}))
    song = waiting_songs([music], ["trk_1"])[0]
    chops = replace(song, text="deep future garage, soft pitched synth chops, warm pads, "
                               "instrumental")
    sent = songs_prompt(Brief(direction={}, songs=[chops], recent=[]))
    assert "chops" not in sent and "soft filtered synth stabs" in sent


def test_a_winter_theme_adds_loud_brass_and_cheesy_pop_to_exclude() -> None:
    from plm_platform.dashboard.director import THEME_EXCLUDES

    assert exclude_text("harsh lead synth", "vocals, singing, choir", THEME_EXCLUDES) == (
        "vocals, singing, choir, loud brass, cheesy pop, harsh lead synth")
    assert exclude_text("a", "vocals, singing, choir, drums, percussion",
                        THEME_EXCLUDES) == (
        "vocals, singing, choir, drums, percussion, loud brass")


def test_lyrics_problem_enforces_bracket_only_evolving_structure() -> None:
    good_lyrics = (
        "[Intro: airy synth pad, faint celesta]\n"
        "[Verse: warm chords, soft sub bass, light groove]\n"
        "[Chorus: fuller analog pad layers, steady pulse]\n"
        "[Bridge: stripped-back pads, chord shift, shimmering bell]\n"
        "[Outro: warm pad fade out]"
    )
    assert lyrics_problem(good_lyrics) is None
    assert "not bracket-only" in str(lyrics_problem(good_lyrics + "\nsilent night"))
    assert "only 2 line" in str(lyrics_problem("[Intro: pad]\n[Outro: fade]"))
    assert "distinct section" in str(lyrics_problem(
        "[Loop: a]\n[Loop: b]\n[Loop: c]\n[Loop: d]"))
    assert "vocal" in str(lyrics_problem(good_lyrics.replace("airy synth pad", "choir pad")))
    assert "chops" in str(lyrics_problem(good_lyrics.replace("airy synth pad", "synth chops")))
    assert "song without drums" in str(lyrics_problem(
        "[Intro: airy synth pad]\n[Verse: soft sleigh bells]\n"
        "[Bridge: chord shift]\n[Outro: fade]", drumless=True))


def _fake_songs(n: int, *, drumless_indices: tuple[int, ...] = ()) -> list[Song]:
    out = []
    for i in range(n):
        excl = "vocals, singing, choir, drums, percussion" if i in drumless_indices else "vocals, singing, choir"
        out.append(Song(
            stem=f"trk_{i:02d}-v1",
            code="v1",
            sheet=Path(f"trk_{i:02d}.prompts.txt"),
            record=Path(f"trk_{i:02d}.songs.json"),
            field="Styles",
            text="deep future garage, focused, 88 BPM, D minor, warm sub bass, soft pad, instrumental",
            exclude=excl,
            lines=("Styles (80 characters; paste all of it into Styles):",
                   "deep future garage, focused, 88 BPM, D minor, warm sub bass, soft pad, instrumental",
                   f"Exclude styles: {excl}"),
            facts=Facts(bpm=88, key="D minor" if i % 2 == 0 else "F major",
                        moods=("focused", "calm"), seconds=180, instrumental=True),
        ))
    return out


def test_playlist_blueprint_rotates_lanes_arcs_and_bell_relief() -> None:
    songs = _fake_songs(20, drumless_indices=(3, 8, 14))
    bps = playlist_blueprint(songs, theme="Christmas, year end")
    assert len(bps) == 20
    lanes = [bp["lane"] for bp in bps]
    assert len(set(lanes)) == 5
    assert all(lanes[i] != lanes[i - 1] for i in range(1, len(lanes)))
    arcs = [bp["lyrics_arc"] for bp in bps]
    assert len(set(arcs)) == 5
    assert all(arcs[i] != arcs[i - 1] for i in range(1, len(arcs)))
    warm = [bp for bp in bps if bp["bell_role"] == "warm_harmony"]
    bell = [bp for bp in bps if bp["bell_role"] == "bell"]
    assert 6 <= len(warm) <= 8 and len(warm) + len(bell) == 20
    for idx in (3, 8, 14):
        assert bps[idx]["drumless"] is True
        assert "no drums" in bps[idx]["rhythm"]
        if bps[idx]["bell_role"] == "bell":
            assert bps[idx]["suggested_bell"] != "sleigh bells"


def test_warm_harmony_slot_refuses_bells_and_accepts_warm_christmas_keys() -> None:
    seasonal = seasonal_sounds("Christmas, year end")
    templates = ["deep future garage, focused, warm sub bass, soft pad, instrumental"]
    no_bell = ("christmas electronic jazz chill, warm holiday chords, focused, 84 BPM, "
               "D minor, warm rhodes, felt piano, soft string pad, intimate studio room, "
               "instrumental")
    assert styles_problem(no_bell, FACTS, templates=templates, seasonal=seasonal,
                          require_bell=False) is None
    with_bell = ("christmas electronic jazz chill, focused, 88 BPM, D minor, warm rhodes, "
                 "faint celesta, instrumental")
    assert "warm-harmony slot" in str(styles_problem(
        with_bell, FACTS, templates=templates, seasonal=seasonal, require_bell=False))
    # Novelty instrument stays blocked.
    assert "trumpet" in str(styles_problem(
        "christmas electronic jazz chill, warm holiday chords, trumpet, instrumental",
        FACTS, templates=templates, seasonal=seasonal, require_bell=False))


def test_album_variety_problems_flags_excess_repetition() -> None:
    openings = ["christmas future garage", "christmas analog chillwave",
                "christmas ambient space synth", "christmas minimal dub electronica",
                "christmas electronic jazz chill"]
    arcs = [
        "[Intro: a]\n[Build: b]\n[Warm Swell: c]\n[Break: d]\n[Outro: e]",
        "[Intro: a]\n[Groove A: b]\n[Breakdown: c]\n[Groove B: d]\n[Outro: e]",
        "[Solo Intro: a]\n[Verse: b]\n[Chorus: c]\n[Bridge: d]\n[Solo Outro: e]",
        "[Opening Movement: a]\n[Development: b]\n[Harmonic Shift: c]\n[Fade Out: d]",
    ]
    good = [
        (f"s{i}", f"{openings[i % 5]}, space_{i // 3}, inst_{i % 6}, instrumental", arcs[i % 4])
        for i in range(20)
    ]
    assert album_variety_problems(good) == {}

    # Adjacent duplicate opening genre
    adj = list(good)
    adj[1] = ("s1", f"{openings[0]}, space_x, inst_x, instrumental", arcs[1])
    assert "previous song" in str(album_variety_problems(adj).get("s1"))

    # Repeated exact phrase > 30% (max 6 of 20)
    same_rev = [
        (f"s{i}", f"{openings[i % 5]}, warm cozy holiday reverb, inst_{i % 6}, instrumental",
         arcs[i % 4])
        for i in range(20)
    ]
    flagged = album_variety_problems(same_rev)
    assert len(flagged) >= 1 and any("warm cozy holiday reverb" in r for r in flagged.values())


def test_substyle_lanes_keep_videos_distinct_across_all_nine_substyles() -> None:
    songs = _fake_songs(10, drumless_indices=(2, 6))
    substyles = (
        ("future_garage_focus", "Future garage"),
        ("downtempo_synth", "Downtempo synth"),
        ("ambient_breakbeat", "Ambient breakbeat"),
        ("minimal_pulse", "Minimal pulse"),
        ("deep_work_chillstep", "Deep-work chillstep"),
        ("restrained_retro_future", "Restrained retro-future"),
        ("organic_electronic", "Organic electronic"),
        ("soft_cyber_electronica", "Soft cyber electronica"),
        ("piano_synth_concentration", "Piano & synth concentration"),
    )
    lane_openings: dict[str, set[str]] = {}
    for canonical, label in substyles:
        by_id = playlist_blueprint(songs, subgenre=canonical)
        by_label = playlist_blueprint(songs, subgenre=label)
        assert by_id == by_label
        openings = {bp["opening_style"] for bp in by_id}
        assert len(openings) == 5
        assert all("christmas" not in op.lower() for op in openings)
        assert all("bell_role" not in bp for bp in by_id)
        assert all(by_id[i]["lane"] != by_id[i - 1]["lane"] for i in range(1, len(by_id)))
        lane_openings[canonical] = openings
        # Themed run prefixes christmas onto this sub-style's own lanes
        themed = playlist_blueprint(songs, theme="Christmas", subgenre=canonical)
        assert all(bp["opening_style"].startswith("christmas ") for bp in themed)
        assert any(bp["bell_role"] == "warm_harmony" for bp in themed)
        assert any(bp["bell_role"] == "bell" for bp in themed)
    # Different sub-styles have zero overlapping opening lane tags
    assert lane_openings["ambient_breakbeat"].isdisjoint(lane_openings["downtempo_synth"])
    assert lane_openings["ambient_breakbeat"].isdisjoint(lane_openings["organic_electronic"])
    assert lane_openings["downtempo_synth"].isdisjoint(lane_openings["organic_electronic"])


def test_claudes_exclude_starts_with_the_vocal_items() -> None:
    assert exclude_text("harsh lead synth, Vocals, EDM drop", "vocals, singing, choir") == (
        "vocals, singing, choir, harsh lead synth, EDM drop")
    assert exclude_text("a, b, c, d", "vocals, singing, choir, drums, percussion") == (
        "vocals, singing, choir, drums, percussion, a")


def test_an_exclude_may_name_vocals_but_not_the_instrumental_itself() -> None:
    assert exclude_problem("vocals, harsh hi-hats, sudden drops") is None
    assert exclude_problem("instrumental, piano") is not None
    assert exclude_problem("x" * 1001) is not None
    assert exclude_problem("anything like Burial") is not None


# -- song sheets written by P4 -------------------------------------------------------------------


def _p4_sheet(inbox: Path, track: str = "trk_1", *, plan: str = "gen_plan_1") -> Any:
    """P4's Suno adapter writes the sheet and songs.json for two instrumental songs."""
    from music_factory.domain.models import GenerationRequest
    from music_factory.providers.suno_manual import SunoManualAdapter, SunoManualSettings

    adapter = SunoManualAdapter(SunoManualSettings(inbox=inbox, model_version="v4.5"))
    requests = [GenerationRequest(
        track_spec_id=track, experiment_id="exp_1", vocal_mode="instrumental",
        plan_id=plan, variant_code=f"v{n}", duration_seconds=180,
        duration_min_seconds=150, duration_max_seconds=210,
        negative_prompt="low quality, harsh frequencies",
        prompt=(f"ELECTRONIC track. mood: focused, calm. for deep work. 84 BPM. "
                f"instrumental, no vocals. harmonic key: D_minor. energy: low. "
                f"foreground lead: lead_{n}.")) for n in (1, 2)]
    adapter.awaiting_audio(requests)
    return adapter, requests


class FakeRunner:
    def __init__(self, answer: Mapping[str, Any] | Exception) -> None:
        self.answer = answer
        self.calls: list[dict[str, Any]] = []

    def __call__(self, system: str, prompt: str, schema: Mapping[str, Any],
                 timeout: float) -> Reply:
        self.calls.append({"system": system, "prompt": prompt, "schema": schema,
                           "timeout": timeout})
        if isinstance(self.answer, Exception):
            raise self.answer
        return Reply(dict(self.answer), "claude-test-model")


def _director(tmp_path: Path, runner: Any) -> Director:
    return Director(runner=runner, model="sonnet", log_path=tmp_path / "director" / "log.jsonl",
                    clock=FixedClock(NOW), spawn=lambda job: job())


def _answer(stems: list[str], texts: list[str] | None = None) -> dict[str, Any]:
    texts = texts or [GOOD, GOOD.replace("soft analog pluck", "glassy fm bells")]
    lyrics = (
        "[Intro: airy synth pad, soft space]\n"
        "[Verse: warm chords, soft sub bass, steady groove]\n"
        "[Chorus: fuller warm synth layers, subtle texture lift]\n"
        "[Bridge: stripped-back floating pad, chord shift]\n"
        "[Outro: warm pad fade out]"
    )
    return {"songs": [{"stem": s, "styles": t, "exclude": "vocals, harsh hi-hats",
                       "lyrics": lyrics}
                      for s, t in zip(stems, texts, strict=True)],
            "review": "Song 1 leads with piano, song 2 with marimba; both away from the "
                      "last video's pads."}


class _Store:
    def __init__(self) -> None:
        self.runs_list: list[dict[str, Any]] = [
            {"workflow_id": "wf_old", "experiment_id": "exp_0", "state": "PUBLISHED",
             "style": "minimal_pulse", "title": "Old Focus",
             "created_at": "2026-11-20T10:00:00+00:00",
             "updated_at": "2026-11-21T10:00:00+00:00"},
            {"workflow_id": "wf_1", "experiment_id": "exp_1", "state": "HELD",
             "style": "downtempo_synth", "title": None, "length": [5400, 6000],
             "created_at": "2026-11-27T08:00:00+00:00",
             "updated_at": "2026-11-27T08:30:00+00:00"}]

    def runs(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.runs_list]

    def track_ids(self, experiment_id: str) -> list[str]:
        return {"exp_1": ["trk_1"], "exp_0": ["trk_0"]}.get(experiment_id, [])

    def transitions(self, workflow_id: str) -> list[dict[str, Any]]:
        return []

    def packages(self, experiment_id: str) -> list[dict[str, Any]]:
        return []


SONGS_HOLD = {"case_id": "case_songs", "reason_code": "MANUAL_AUDIO_AWAITED",
              "pipeline": {"run_state": "HELD", "workflow_id": "wf_1"}}


def _wired(tmp_path: Path, runner: Any) -> tuple[Any, Path]:
    studio, _ = _studio(tmp_path, [SONGS_HOLD])
    music = tmp_path / "music"
    (music / "trk_1.prompts.txt").unlink()  # the fixture's hand-written sheet
    _p4_sheet(music)
    (music / "imported" / "gen_plan_0").mkdir(parents=True)  # the last video, archived
    _p4_sheet(music / "imported" / "gen_plan_0", "trk_0", plan="gen_plan_0")
    studio.store = _Store()
    studio.director = _director(tmp_path, runner)
    return studio, music


def test_claude_writes_each_songs_styles_once_and_p4_keeps_showing_them(
        tmp_path: Path) -> None:
    runner = FakeRunner({})
    studio, music = _wired(tmp_path, runner)
    stems = [s.stem for s in waiting_songs([music], ["trk_1"])]
    assert stems == ["trk_1-v1", "trk_1-v2"]
    runner.answer = _answer(stems)

    studio.projects()  # the list page's poll starts the director for the waiting run

    (call,) = runner.calls
    sent = call["prompt"]
    assert "84" in sent and "D minor" in sent and "Downtempo synth" in sent
    assert "lead 1" in sent  # the template's Styles text
    assert "Old Focus" in sent and "lead 2" in sent  # the last video's prompts
    record = json.loads((music / "trk_1.songs.json").read_text(encoding="utf-8"))
    assert record["written_by"] == "claude"
    assert record["director"]["model"] == "claude-test-model"
    assert record["director"]["at"] == NOW.isoformat()
    assert "marimba" in record["director"]["review"]
    first = record["songs"]["v1"]
    assert first["written_by"] == "claude" and "lead 1" in first["template_prompt"]
    assert first["lines"][1] == GOOD
    assert first["lines"][0].startswith(f"Styles ({len(GOOD)} characters;")
    assert "Exclude styles: vocals, singing, choir, harsh hi-hats" in first["lines"]
    sheet = (music / "trk_1.prompts.txt").read_text(encoding="utf-8")
    assert GOOD in sheet and "glassy fm bells" in sheet and "lead 1" not in sheet

    # The Studio shows the texts and who wrote them.
    page = studio.project(2)
    (shown,) = page["songs"]["sheets"]
    assert shown["director"]["written_by"] == "claude"
    assert "marimba" in shown["director"]["review"]
    assert shown["songs"][0]["fields"][1] == {"label": "Styles", "text": GOOD}

    # Stored once: another poll, or a restarted dashboard, asks Claude nothing.
    studio.projects()
    studio.director = _director(tmp_path, runner)
    studio.projects()
    assert len(runner.calls) == 1

    # P4 re-renders the sheet from songs.json: Claude's text stays.
    _p4_sheet(music)
    assert GOOD in (music / "trk_1.prompts.txt").read_text(encoding="utf-8")

    log = [json.loads(line) for line in
           (tmp_path / "director" / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(e["what"], e["ok"], e["accepted"]) for e in log] == [("song_prompts", True, 2)]
    assert "seconds" in log[0]


def test_a_song_whose_text_fails_a_check_keeps_the_template(tmp_path: Path) -> None:
    runner = FakeRunner({})
    studio, music = _wired(tmp_path, runner)
    before = json.loads((music / "trk_1.songs.json").read_text(encoding="utf-8"))
    runner.answer = _answer(["trk_1-v1", "trk_1-v2"],
                            [GOOD, GOOD.replace("84 BPM", "96 BPM")])
    studio.projects()
    record = json.loads((music / "trk_1.songs.json").read_text(encoding="utf-8"))
    assert record["songs"]["v1"]["written_by"] == "claude"
    second = record["songs"]["v2"]
    assert second["written_by"] == "template" and "BPM" in second["director_refused"]
    assert second["lines"] == before["songs"]["v2"]["lines"]
    (entry,) = [json.loads(x) for x in (tmp_path / "director" / "log.jsonl").read_text(
        encoding="utf-8").splitlines()]
    assert entry["accepted"] == 1 and "BPM" in entry["refused"]["trk_1-v2"]


@pytest.mark.parametrize("failure", [
    DirectorUnavailable("invalid_json", "no structured answer"),
    {"songs": "not a list"},
    {"review": "no songs at all"},
])
def test_when_claude_fails_every_template_text_is_kept(tmp_path: Path, failure: Any) -> None:
    runner = FakeRunner(failure)
    studio, music = _wired(tmp_path, runner)
    sheet_before = (music / "trk_1.prompts.txt").read_text(encoding="utf-8")
    lines_before = json.loads((music / "trk_1.songs.json").read_text(
        encoding="utf-8"))["songs"]["v1"]["lines"]
    studio.projects()
    assert (music / "trk_1.prompts.txt").read_text(encoding="utf-8") == sheet_before
    record = json.loads((music / "trk_1.songs.json").read_text(encoding="utf-8"))
    assert record["songs"]["v1"]["lines"] == lines_before
    assert record["written_by"] == "template" and record["director"]["reason"]
    (entry,) = [json.loads(x) for x in (tmp_path / "director" / "log.jsonl").read_text(
        encoding="utf-8").splitlines()]
    assert entry["ok"] is False and entry["fallback"]
    studio.projects()
    assert len(runner.calls) == 1  # not asked again: the sheet stays as the owner sees it


@pytest.mark.parametrize("failure", [
    DirectorUnavailable("timeout", "no answer in 180 s"),
    DirectorUnavailable("claude_error", "usage limit reached"),
    DirectorUnavailable("claude_not_installed", "no claude on PATH"),
])
def test_a_transient_failure_leaves_the_record_open_and_is_asked_again(
        tmp_path: Path, failure: Any) -> None:
    """Plan §1.7: a usage limit or a timeout closed a song record for good."""
    runner = FakeRunner(failure)
    studio, music = _wired(tmp_path, runner)
    before = (music / "trk_1.songs.json").read_text(encoding="utf-8")
    studio.projects()
    assert (music / "trk_1.songs.json").read_text(encoding="utf-8") == before  # still open
    (entry,) = _log(tmp_path)
    assert entry["ok"] is False and entry["retry"] is True and entry["calls"] == 1
    studio.projects()
    assert len(runner.calls) == 1  # not before the retry delay
    studio.director.retry_seconds = 0
    studio.director._retry_at = dict.fromkeys(studio.director._retry_at, 0.0)
    runner.answer = _answer(["trk_1-v1", "trk_1-v2"])
    studio.projects()
    assert len(runner.calls) == 2
    record = json.loads((music / "trk_1.songs.json").read_text(encoding="utf-8"))
    assert record["written_by"] == "claude"
    studio.projects()
    assert len(runner.calls) == 2  # stored once


def test_a_saved_song_is_never_rewritten(tmp_path: Path) -> None:
    runner = FakeRunner({})
    _, music = _wired(tmp_path, runner)
    (music / "trk_1-v1.wav").write_bytes(b"RIFF....WAVE")
    assert [s.stem for s in waiting_songs([music], ["trk_1"])] == ["trk_1-v2"]


# -- the Start menu's suggestion ----------------------------------------------------------------


def _start_studio(tmp_path: Path, runner: Any) -> Any:
    studio, _ = _studio(tmp_path, [])
    studio.store = _Store()
    studio.styles = lambda: {"available": ["minimal_pulse", "organic_electronic"],
                             "recent": [{"subgenre": "minimal_pulse", "at": "2026-11-26"}]}
    studio.director = _director(tmp_path, runner)
    return studio


def test_start_shows_claudes_suggested_style_from_p2s_list(tmp_path: Path) -> None:
    runner = FakeRunner({"subgenre": "organic_electronic",
                         "reason": "The last video was minimal pulse; organic textures contrast."})
    studio = _start_studio(tmp_path, runner)
    suggestion = studio.start_options()["styles"]["suggestion"]
    assert suggestion["state"] == "ready" and suggestion["subgenre"] == "organic_electronic"
    assert "minimal pulse" in suggestion["reason"]
    assert runner.calls[0]["schema"]["properties"]["subgenre"]["enum"] == [
        "minimal_pulse", "organic_electronic"]
    assert "Old Focus" in runner.calls[0]["prompt"]
    studio.start_options()
    assert len(runner.calls) == 1  # cached until the list of last videos changes


def test_a_suggestion_outside_p2s_list_is_not_shown(tmp_path: Path) -> None:
    runner = FakeRunner({"subgenre": "future_garage_focus", "reason": "fresh"})
    studio = _start_studio(tmp_path, runner)
    suggestion = studio.start_options()["styles"]["suggestion"]
    assert suggestion["state"] == "unavailable" and "subgenre" not in suggestion


def test_the_start_page_never_waits_for_claude(tmp_path: Path) -> None:
    jobs: list[Any] = []
    studio = _start_studio(tmp_path, FakeRunner({"subgenre": "minimal_pulse", "reason": "r"}))
    studio.director.spawn = jobs.append  # the job is queued, not run
    assert studio.start_options()["styles"]["suggestion"] == {"state": "thinking"}
    jobs[0]()
    assert studio.start_options()["styles"]["suggestion"]["subgenre"] == "minimal_pulse"


# -- off switch and the CLI ---------------------------------------------------------------------


def test_the_director_can_be_turned_off(tmp_path: Path) -> None:
    off = director_from_env({"PLM_STUDIO_DIRECTOR": "off"}, dotenv_path=tmp_path / "none.env")
    assert not off.enabled
    on = director_from_env({}, dotenv_path=tmp_path / "none.env")
    assert on.enabled and on.model
    runner = FakeRunner(_answer(["trk_1-v1", "trk_1-v2"]))
    studio, music = _wired(tmp_path, runner)
    studio.director = off
    studio.projects()
    assert runner.calls == []
    assert "written_by" not in json.loads((music / "trk_1.songs.json").read_text(
        encoding="utf-8"))
    assert studio.start_options()["styles"].get("suggestion") is None


def test_the_cli_runs_headless_without_tools_or_project_context() -> None:
    argv = claude_argv(["claude.exe"], "sonnet", "be brief", {"type": "object"})
    assert argv[:2] == ["claude.exe", "-p"]
    for flag in ("--output-format", "--json-schema", "--model", "--tools",
                 "--no-session-persistence", "--safe-mode", "--system-prompt"):
        assert flag in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--output-format") + 1] == "json"


def test_the_cli_answer_is_read_from_its_structured_output() -> None:
    out = json.dumps({"type": "result", "subtype": "success", "is_error": False,
                      "result": "", "structured_output": {"subgenre": "x", "reason": "y"},
                      "modelUsage": {"claude-sonnet-test": {}}})
    reply = parse_cli_output(out, 0, "")
    assert reply.answer == {"subgenre": "x", "reason": "y"}
    assert reply.model == "claude-sonnet-test"
    helper_first = json.dumps({"type": "result", "is_error": False, "result": "",
                               "structured_output": {"x": 1}, "modelUsage": {
                                   "claude-haiku-test": {"outputTokens": 40},
                                   "claude-sonnet-test": {"outputTokens": 900}}})
    assert parse_cli_output(helper_first, 0, "").model == "claude-sonnet-test"
    with pytest.raises(DirectorUnavailable, match="usage"):
        parse_cli_output(json.dumps({"type": "result", "is_error": True,
                                     "result": "Claude usage limit reached"}), 1, "")
    with pytest.raises(DirectorUnavailable, match="invalid_json"):
        parse_cli_output("not json", 0, "")


def test_the_cli_timeout_is_a_fallback(tmp_path: Path) -> None:
    from plm_platform.dashboard.director import cli_runner

    def slow(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="claude", timeout=kwargs["timeout"])

    runner = cli_runner("sonnet", command=["claude.exe"], run=slow)
    with pytest.raises(DirectorUnavailable, match="timeout"):
        runner("s", "p", {"type": "object"}, 0.1)


# -- thumbnail prompts (owner 2026-11-28: the three prompts repeated video to video) ------------

OLD_PKG = "mpkg_0000000000000001"
ART_HOLD = {"case_id": "case_art", "reason_code": "THUMBNAIL_ART_AWAITED",
            "pipeline": {"run_state": "HELD", "workflow_id": "wf_1"},
            "details": {"media_package_ids": [PKG]}}
SCENE = ("Photorealistic wide view from a glass studio high above a misty pine valley at "
         "first light, a single walnut desk with a closed laptop, pale gold sun against "
         "cool grey fog, huge empty sky, no people")


def _p6_job(inbox: Path, package_id: str) -> None:
    """P6's own job writer, so the director is proven against the format P6 writes."""
    from media_factory.thumbnail_art.guide import build_prompts, load_style_guide
    from media_factory.thumbnail_art.inbox import write_job

    guide = load_style_guide()
    write_job(inbox, package_id=package_id, title=f"Focus video {package_id[-4:]}",
              guide_version=guide.guide_version,
              prompts=build_prompts(guide, package_id=package_id, thumbnail_family=None,
                                    visual_world="rainy_night_desk"))


def _art_wired(tmp_path: Path, runner: Any) -> tuple[Any, Path]:
    studio, _ = _studio(tmp_path, [ART_HOLD])
    art = tmp_path / "art"
    (art / PKG / "job.json").unlink()  # the fixture's hand-written job
    _p6_job(art, OLD_PKG)  # the last video's pictures
    _p6_job(art, PKG)
    studio.store = _Store()
    studio.store.packages = lambda experiment_id: (
        [{"media_package_id": PKG, "status": "awaiting_thumbnail_art"}]
        if experiment_id == "exp_1" else [])
    studio.director = _director(tmp_path, runner)
    return studio, art


def _art_answer(phrases: tuple[str, str, str] = ("MORNING SHIFT", "WORK BLOCK",
                                                  "CLEAR DESK")) -> dict[str, Any]:
    return {"pictures": [
        {"letter": letter, "scene": f"{SCENE}, picture {letter}", "phrase": phrase,
         "text_zone": "upper_left" if letter == "A" else "top"}
        for letter, phrase in zip("ABC", phrases, strict=True)],
        "review": "A dawn valley, B and C away from last week's night city."}


def _log(tmp_path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in (tmp_path / "director" / "log.jsonl").read_text(
        encoding="utf-8").splitlines()]


@pytest.mark.parametrize(("scene", "phrase", "zone", "why"), [
    (SCENE, "MORNING SHIFT", "top", None),
    (SCENE, "focus.", "upper_left", None),
    (SCENE + ", no hands or faces", "MORNING SHIFT", "upper_right", None),
    # outside review 2026-12-18: a back-view figure is welcome
    (SCENE + ", the back-view silhouette of a person wearing headphones at the desk",
     "LOCK IN", "upper_left", None),
    (SCENE, "40 HZ FOCUS", "top", "phrase"),
    (SCENE, "SLEEP DEEP", "top", "sleep"),
    (SCENE, "ADHD FOCUS", "top", "claim"),
    (SCENE, "FOUR WORD FOCUS PHRASE", "top", "phrase"),
    (SCENE, "CONCENTRATION SESSION", "top", "20 characters"),
    (SCENE, "MORNING SHIFT", "lower_left", "text zone"),
    (SCENE + ", a sign reading \"OPEN\"", "MORNING SHIFT", "top", "scene quotes"),
    (SCENE + ", two hands typing on a keyboard", "MORNING SHIFT", "top", "hands"),
    (SCENE + ", see www.example.com", "MORNING SHIFT", "top", "URL"),
    (SCENE + ", in the style of a famous photographer", "MORNING SHIFT", "top", "artist"),
    (SCENE * 12, "MORNING SHIFT", "top", "1800"),
])
def test_a_picture_is_checked_before_it_is_used(scene: str, phrase: str, zone: str,
                                                why: str | None) -> None:
    problem = art_problem(scene, phrase, zone)
    if why is None:
        assert problem is None, problem
    else:
        assert problem is not None and why.lower() in problem.lower(), problem


def test_a_phrase_of_a_recent_video_is_refused() -> None:
    problem = art_problem(SCENE, "MORNING SHIFT", "top", taken=["morning shift"])
    assert problem is not None and "repeats" in problem


def test_claude_writes_the_three_picture_prompts_once(tmp_path: Path) -> None:
    runner = FakeRunner(_art_answer())
    studio, art = _art_wired(tmp_path, runner)
    template = json.loads((art / PKG / "job.json").read_text(encoding="utf-8"))
    old = json.loads((art / OLD_PKG / "job.json").read_text(encoding="utf-8"))

    studio.projects()  # the list page's poll starts the director for the waiting package

    (call,) = runner.calls
    sent = call["prompt"]
    assert "Sunlit or twilight desk with dramatic view" in sent  # A's look (the default)
    assert "Write pure visual photography" in sent  # the guide's rules, as context
    assert "alpine valley at golden hour" in sent  # a gold-standard example
    assert template["variants"][1]["prompt"][:60] in sent  # the template, to move away from
    assert old["variants"][0]["text"] in sent and old["title"] in sent  # the last video
    assert "Downtempo synth" in sent
    # A/B/C are tested against each other: only A is set in the video's world.
    assert "Only A uses the video's visual world" in call["system"]
    assert sent.count("outside the video's visual world") == 2
    job = json.loads((art / PKG / "job.json").read_text(encoding="utf-8"))
    assert job["written_by"] == "claude" and job["director"]["model"] == "claude-test-model"
    assert "dawn valley" in job["director"]["review"]
    for before, after, letter in zip(template["variants"], job["variants"], "ABC",
                                     strict=True):
        assert after["written_by"] == "claude"
        assert after["style_id"] == before["style_id"]  # P2 still learns from A's style
        assert after["variant_key"] == before["variant_key"]
        assert after["template_prompt"] == before["prompt"]
        assert after["template_text"] == before["text"]
        # guide 2026-12-18: the scene only, and where the import draws the phrase
        assert after["prompt"] == f"{SCENE}, picture {letter}"
        assert after["text_zone"] == ("upper_left" if letter == "A" else "top")
    assert [v["text"] for v in job["variants"]] == ["MORNING SHIFT", "WORK BLOCK", "CLEAR DESK"]
    md = (art / PKG / "PROMPTS.md").read_text(encoding="utf-8")
    assert md.count(SCENE) == 3 and '(text: "WORK BLOCK")' in md
    assert template["variants"][0]["prompt"] not in md

    page = studio.project(2)
    (shown,) = page["art"]
    assert shown["director"]["written_by"] == "claude" and not shown["director"]["writing"]
    assert shown["variants"][0]["text"] == "MORNING SHIFT"

    # Stored once: another poll, or a restarted dashboard, asks Claude nothing.
    studio.projects()
    studio.director = _director(tmp_path, runner)
    studio.projects()
    assert len(runner.calls) == 1
    (entry,) = _log(tmp_path)
    assert entry["what"] == "thumbnail_prompts" and entry["accepted"] == 3 and entry["stored"]


def test_the_picture_request_carries_the_owners_theme(tmp_path: Path) -> None:
    runner = FakeRunner(_art_answer())
    studio, _ = _art_wired(tmp_path, runner)
    studio.director.remember_run_theme("wf_1", "Christmas / year-end")
    studio.projects()
    (call,) = runner.calls
    assert '"owner_theme": "Christmas / year-end"' in call["prompt"]
    assert "string lights" in call["system"] and "No Santa" in call["system"]


def test_a_picture_that_does_not_show_the_theme_keeps_a_themed_template(
        tmp_path: Path) -> None:
    """Owner 2026-12-21: unmistakably warm Christmasy, never cold or dark."""
    from plm_platform.dashboard.director import WINTER_SCENE

    answer = _art_answer()
    answer["pictures"][0]["scene"] += ", a warmly lit decorated Christmas tree by the window"
    answer["pictures"][1]["scene"] = ("Photorealistic wide view from a cold dark blue room "
                                      "with a pine tree outside in icy twilight")
    studio, art = _art_wired(tmp_path, FakeRunner(answer))
    studio.director.remember_run_theme("wf_1", "Christmas / year-end")
    studio.projects()
    job = json.loads((art / PKG / "job.json").read_text(encoding="utf-8"))
    a, b, c = job["variants"]
    assert a["written_by"] == "claude" and WINTER_SCENE not in a["prompt"]
    assert b["written_by"] == "template" and "cold or dark" in b["director_refused"]
    assert c["written_by"] == "template" and "the theme" in c["director_refused"]
    for kept in (b, c):
        assert kept["prompt"].endswith(WINTER_SCENE)
    assert (art / PKG / "PROMPTS.md").read_text(encoding="utf-8").count(WINTER_SCENE) == 2


def test_a_scene_never_names_a_genre_or_mixes_rain_and_snow() -> None:
    """Gemini review of project #24's pictures (2026-12-21)."""
    assert "genre" in str(art_problem(f"{SCENE}, a future-garage cityscape", "DEEP FOCUS",
                                      "top"))
    assert "slush" in str(art_problem(f"{SCENE}, rain on the glass and snow drifting past",
                                      "DEEP FOCUS", "top"))
    assert art_problem(f"{SCENE}, snow drifting past the glass", "DEEP FOCUS", "top") is None


def test_a_picture_that_fails_a_check_keeps_the_template(tmp_path: Path) -> None:
    runner = FakeRunner({})
    studio, art = _art_wired(tmp_path, runner)
    old = json.loads((art / OLD_PKG / "job.json").read_text(encoding="utf-8"))
    template = json.loads((art / PKG / "job.json").read_text(encoding="utf-8"))
    runner.answer = _art_answer(("MORNING SHIFT", "WORK BLOCK", old["variants"][0]["text"]))
    studio.projects()
    job = json.loads((art / PKG / "job.json").read_text(encoding="utf-8"))
    assert [v["written_by"] for v in job["variants"]] == ["claude", "claude", "template"]
    assert job["variants"][2]["prompt"] == template["variants"][2]["prompt"]
    assert "repeats" in job["variants"][2]["director_refused"]


def test_a_transient_failure_leaves_the_pictures_open(tmp_path: Path) -> None:
    runner = FakeRunner(DirectorUnavailable("timeout", "no answer in 180 s"))
    studio, art = _art_wired(tmp_path, runner)
    studio.director.retry_seconds = 0
    studio.projects()
    assert "written_by" not in json.loads((art / PKG / "job.json").read_text(encoding="utf-8"))
    runner.answer = _art_answer()
    studio.projects()
    assert len(runner.calls) == 2
    assert json.loads((art / PKG / "job.json").read_text(encoding="utf-8"))[
        "written_by"] == "claude"


@pytest.mark.parametrize("failure", [
    DirectorUnavailable("invalid_json", "no structured answer"),
    {"pictures": "not a list", "review": ""},
])
def test_when_claude_fails_the_template_pictures_are_kept(tmp_path: Path,
                                                          failure: Any) -> None:
    runner = FakeRunner(failure)
    studio, art = _art_wired(tmp_path, runner)
    md_before = (art / PKG / "PROMPTS.md").read_text(encoding="utf-8")
    template = json.loads((art / PKG / "job.json").read_text(encoding="utf-8"))
    studio.projects()
    job = json.loads((art / PKG / "job.json").read_text(encoding="utf-8"))
    assert [v["prompt"] for v in job["variants"]] == [v["prompt"] for v in template["variants"]]
    assert job["written_by"] == "template" and job["director"]["reason"]
    assert (art / PKG / "PROMPTS.md").read_text(encoding="utf-8") == md_before
    studio.projects()
    assert len(runner.calls) == 1  # not asked again


def test_pictures_the_owner_started_are_never_rewritten(tmp_path: Path) -> None:
    runner = FakeRunner(_art_answer())
    studio, art = _art_wired(tmp_path, runner)
    (art / PKG / "A.png").write_bytes(b"\x89PNG")
    assert art_job_open(art / PKG) is None
    studio.projects()
    assert runner.calls == []


def test_an_image_saved_while_claude_writes_keeps_the_template(tmp_path: Path) -> None:
    art = tmp_path / "art"

    class OwnerSavesB(FakeRunner):
        def __call__(self, *args: Any) -> Reply:
            (art / PKG / "B.png").write_bytes(b"\x89PNG")  # while Claude is thinking
            return super().__call__(*args)

    runner = OwnerSavesB(_art_answer())
    jobs: list[Any] = []
    studio, _ = _art_wired(tmp_path, runner)
    studio.director.spawn = jobs.append  # the job is queued, not run
    studio.projects()
    assert studio.project(2)["art"][0]["director"]["writing"]
    template = (art / PKG / "job.json").read_text(encoding="utf-8")
    jobs[0]()
    assert len(runner.calls) == 1
    assert (art / PKG / "job.json").read_text(encoding="utf-8") == template
    (entry,) = _log(tmp_path)
    assert entry["stored"] is False


def test_the_listening_labels_summary_reaches_the_song_brief(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Phase 3: the owner's labels (media_factory.audio.pair_listening) are read; with
    none labelled there are no rules of thumb."""
    from plm_platform.dashboard.direction import label_rules

    monkeypatch.setenv("PLM_LISTENING_LABELS_FILE", str(tmp_path / "labels.json"))
    import media_factory.audio.pair_listening as listening

    monkeypatch.setattr(listening, "label_summary_facts",
                        lambda: {"labelled_pairs": 0})
    assert label_rules() is None
    monkeypatch.setattr(listening, "label_summary_facts",
                        lambda: {"labelled_pairs": 31, "aspects": {}})
    assert label_rules() == {"labelled_pairs": 31, "aspects": {}}


def test_a_text_with_too_many_phrases_is_refused() -> None:
    """Owner 2026-12-14: Suno follows a short text better than a long one."""
    facts = Facts(bpm=84, key="D minor", moods=("focused",), seconds=180, instrumental=True)
    short = ("downtempo synth electronica, focused, 84 BPM, D minor, soft drums, round bass, "
             "warm pads, soft pluck, instrumental")
    assert styles_problem(short, facts) is None
    long = short + ", " + ", ".join(f"pad {n}" for n in range(PHRASES_MAX))
    assert styles_problem(long, facts, box="Prompt") == (
        f"has {len(long.split(','))} phrases (at most {PHRASES_MAX})")
