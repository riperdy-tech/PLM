"""Studio projects (owner 2026-11-09/10): numbered projects, every step kept, a plain log,
stops explained with what to do, songs replaced from the thumbnail step, cancel, and the
picture import running on its own with a time estimate.

Fakes stand in for the project store, the exception actions and P6; the inbox files are
real files in a temporary folder.
"""

from __future__ import annotations

import asyncio
import struct
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from plm_platform.dashboard.actions import ActionRefused
from plm_platform.dashboard.projects import explain_hold, number_runs, plain_log
from plm_platform.dashboard.studio import wav_seconds

from tests.unit.test_dashboard_studio import PKG, _studio

NOW = datetime(2026, 11, 10, 12, tzinfo=UTC)


def _wav(seconds: float, rate: int = 48000) -> bytes:
    data = b"\x00" * int(seconds * rate * 4)
    fmt = struct.pack("<HHIIHH", 1, 2, rate, rate * 4, 4, 16)
    body = (b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
            + b"LIST" + struct.pack("<I", 4) + b"INFO"
            + b"data" + struct.pack("<I", len(data)) + data)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def test_wav_length_is_read_from_the_header_past_other_chunks(tmp_path: Path) -> None:
    path = tmp_path / "s.wav"
    path.write_bytes(_wav(2.5))
    assert wav_seconds(path) == 2.5
    path.write_bytes(b"not a wav")
    assert wav_seconds(path) is None


def test_projects_are_numbered_by_start_and_test_runs_are_not_projects() -> None:
    runs = [{"workflow_id": "pipeline.b", "created_at": "2026-11-09T10:00:00+00:00"},
            {"workflow_id": "pipeline.gate-x", "created_at": "2026-11-01T10:00:00+00:00"},
            {"workflow_id": "pipeline.a", "created_at": "2026-11-01T09:00:00+00:00"}]
    assert [(r["workflow_id"], r["number"]) for r in number_runs(runs)] == [
        ("pipeline.a", 1), ("pipeline.b", 2)]


def _t(seq: int, to: str, **kw: Any) -> dict[str, Any]:
    return {"sequence": seq, "occurred_at": f"2026-11-09T10:{seq:02d}:00+00:00",
            "to_state": to, "from_state": kw.pop("frm", None), **kw}


def test_the_log_tells_the_story_in_plain_words() -> None:
    log = plain_log([
        _t(1, "IDEA"),
        _t(2, "HELD", frm="GENERATING", step="generate", error_code="manual_audio_awaited"),
        _t(3, "GENERATING", frm="HELD", outputs_json='{"actor": "owner", '
           '"evidence_keys": ["manual_audio_inbox_ref"], "verdicts": []}'),
        _t(4, "GENERATED", frm="GENERATING", step="generate",
           outputs_json='{"candidate_ids": ["a", "b"]}'),
        _t(5, "PASSED", frm="QA", step="qa", outputs_json='{"evaluations": ['
           '{"disposition": "PASSED"}, {"disposition": "QUARANTINED"}]}'),
        _t(6, "HELD", frm="ASSEMBLING", step="assemble", error_code="STEP_PLATFORM_FAULT",
           error_detail="the visual world was used"),
    ])
    assert [(line["kind"], line["text"]) for line in log] == [
        ("step", "Project started"),
        ("wait", "Waiting for you: songs"),
        ("you", "You sent the songs"),
        ("done", "2 song(s) received"),
        ("done", "Songs checked: 1 of 2 passed"),
        ("problem", "Stopped: step platform fault"),
    ]
    assert log[-1]["detail"] == "the visual world was used"


def test_a_stop_says_what_happened_and_whether_the_owner_may_act() -> None:
    case = {"case_id": "c1", "reason_code": "BUDGET_RESERVATION_REFUSED",
            "reviewer_role": "budget_owner", "details": {"error": "upload replayed"}}
    told = explain_hold(case, owner_roles={"production_owner"})
    assert told["title"].startswith("Stopped:") and told["detail"] == "upload replayed"
    assert told["action"] == "retry" and told["owner_may_act"] is False
    assert "budget_owner" in told["blocked_because"]
    yours = explain_hold({"reason_code": "THUMBNAIL_ART_AWAITED",
                          "reviewer_role": "production_owner"},
                         owner_roles={"production_owner"})
    assert yours["your_turn"] is True and yours["action"] == "art"


class FakeStore:
    def __init__(self, held: bool = True) -> None:
        self.held = held

    def runs(self) -> list[dict[str, Any]]:
        return [{"workflow_id": "pipeline.old", "state": "CANCELLED",
                 "created_at": "2026-11-01T00:00:00+00:00",
                 "updated_at": "2026-11-01T00:00:00+00:00", "experiment_id": "exp_old"},
                {"workflow_id": "pipeline.now", "state": "HELD" if self.held else "ASSEMBLING",
                 "created_at": "2026-11-09T00:00:00+00:00",
                 "updated_at": "2026-11-09T01:00:00+00:00", "experiment_id": "exp_now",
                 "style": "minimal_pulse", "length": [5400, 7200], "title": "Night Shift",
                 "media_package_id": PKG, "youtube": None}]

    def transitions(self, workflow_id: str) -> list[dict[str, Any]]:
        return [_t(1, "IDEA")]

    def track_ids(self, experiment_id: str) -> list[str]:
        return ["trk_1"]

    def packages(self, experiment_id: str) -> list[dict[str, Any]]:
        return [{"media_package_id": PKG, "status": "awaiting_thumbnail_art"}]


ART_HOLD = {"case_id": "c-art", "reason_code": "THUMBNAIL_ART_AWAITED",
            "reviewer_role": "production_owner", "required_evidence": ["thumbnail_art_inbox_ref"],
            "details": {"media_package_ids": [PKG]},
            "pipeline": {"run_state": "HELD", "workflow_id": "pipeline.now"}}


def _project_studio(tmp_path: Path, holds: list[dict[str, Any]]) -> Any:
    studio, actions = _studio(tmp_path, holds)
    studio.open_holds = lambda: holds
    studio.store = FakeStore()
    return studio, actions


def test_a_project_page_keeps_every_step_and_its_finished_songs(tmp_path: Path) -> None:
    """Owner: prompts and songs must not disappear once done; every project has a number."""
    studio, _ = _project_studio(tmp_path, [ART_HOLD])
    (tmp_path / "music" / "trk_1-aaaa1111.wav").write_bytes(_wav(1.0))
    (tmp_path / "music" / "trk_1-bbbb2222.wav").write_bytes(_wav(2.0))
    listed = studio.projects()
    assert [p["number"] for p in listed] == [2, 1]  # newest first
    assert listed[0]["your_turn"] is True and listed[0]["style_label"] == "Minimal pulse"
    page = studio.project(2)
    (sheet,) = page["songs"]["sheets"]  # every song saved, still shown
    assert [s["seconds"] for s in sheet["songs"]] == [1.0, 2.0]
    assert page["art_waiting"] is True and page["can_replace_songs"] is True
    assert [v["letter"] for v in page["art"][0]["variants"]] == ["A", "B", "C"]
    assert page["hold"]["title"].startswith("Waiting for you")
    assert page["log"][0]["text"] == "Project started"
    with pytest.raises(ActionRefused, match="project_unknown"):
        studio.project(9)


def test_the_page_says_what_the_pipeline_is_doing_and_for_how_long(tmp_path: Path) -> None:
    """Owner 2026-12-22: the first render showed nothing for 19 minutes (looked stuck)."""
    studio, _ = _project_studio(tmp_path, [ART_HOLD])
    assert studio.project(2)["step"] is None  # the owner's turn, not the pipeline's
    studio.store.held = False
    page = studio.project(2)
    assert page["step"] == {
        "kind": "step", "state": "running", "title": "Building the playlist and the video",
        "next": "Next: you choose the picture for the video.",
        "since": "2026-11-09T01:00:00+00:00", "expected_seconds": 2580}
    assert page["your_turn"] is False and page["problem"] is False
    assert studio.project(1)["step"] is None  # cancelled


def test_received_songs_come_first_and_are_marked(tmp_path: Path) -> None:
    """Owner 2026-12-22: the two songs asked for later were numbered 1 and 2, and the
    received ones offered an upload the Studio then refused (song_not_awaited)."""
    studio, _ = _project_studio(tmp_path, [ART_HOLD])
    music = tmp_path / "music"
    done = music / "imported" / "gen_plan_z"
    done.mkdir(parents=True)
    (done / "trk_9.prompts.txt").write_text(
        "--- Song 1 ---\nSave as: trk_9-v1.wav\nInstrumental: yes\n", encoding="utf-8")
    (done / "trk_9-v1.wav").write_bytes(_wav(1.0))
    studio.store.track_ids = lambda experiment_id: ["trk_1", "trk_9"]
    assert [(x["sheet"], x["received"]) for x in studio.project(2)["songs"]["sheets"]] == [
        ("trk_9.prompts.txt", True), ("trk_1.prompts.txt", False)]


def test_songs_are_replaced_from_the_thumbnail_step(tmp_path: Path) -> None:
    """Owner: at the image step, go back and change a song. The run rewinds to assembly
    without it (the workflow then asks for a new one)."""
    studio, actions = _project_studio(tmp_path, [ART_HOLD])
    with pytest.raises(ActionRefused, match="song_not_in_package"):
        asyncio.run(studio.replace_project_songs(2, ["cand_9"], ""))
    asyncio.run(studio.replace_project_songs(2, ["cand_1"], "too bright"))
    (call,) = actions.calls
    assert call[1] == "c-art" and call[2]["rewind_to"] == "assemble"
    assert call[2]["exclude_candidates"] == ("cand_1",)
    assert "thumbnail_art_inbox_ref" in call[2]
    assert studio.notes()[-1]["kind"] == "replace_song"


def test_a_stop_is_retried_only_by_a_role_the_owner_holds(tmp_path: Path) -> None:
    fault = {"case_id": "c-f", "reason_code": "STEP_PLATFORM_FAULT",
             "reviewer_role": "platform_owner", "required_evidence": ["platform_fix_ref"],
             "details": {"error": "P6 refused"},
             "pipeline": {"run_state": "HELD", "workflow_id": "pipeline.now"}}
    studio, actions = _project_studio(tmp_path, [fault])
    with pytest.raises(ActionRefused, match="owner_lacks_role"):
        asyncio.run(studio.retry_hold("c-f"))

    class Reviewers:
        def roles_of(self, actor: str) -> frozenset[str]:
            return frozenset({"platform_owner"})

    actions.reviewers = Reviewers()
    asyncio.run(studio.retry_hold("c-f"))
    (call,) = actions.calls
    assert call[2]["role"] == "platform_owner" and "P6 refused" in call[2]["platform_fix_ref"]
    with pytest.raises(ActionRefused, match="hold_not_open"):
        asyncio.run(studio.retry_hold("nope"))


@pytest.mark.parametrize("reason", ["SIMULATED_PUBLICATION", "EXTERNAL_WRITE_NOT_AUTHORIZED"])
def test_an_unknown_stop_is_never_retried_with_boilerplate_evidence(
        tmp_path: Path, reason: str) -> None:
    """Review 2026-11-26 #19: Try again filled the evidence of any reviewable hold, so one
    click resumed a simulated publication or an unauthorized write. Only known retryable
    stops get the button; any other says to ask Claude."""
    hold = {"case_id": "c-x", "reason_code": reason, "hold_class": "REVIEWABLE",
            "reviewer_role": "production_owner", "required_evidence": ["publication_ref"],
            "pipeline": {"run_state": "HELD", "workflow_id": "pipeline.now"}}
    told = explain_hold(hold, owner_roles={"production_owner"})
    assert told["action"] is None and "Claude" in told["what"]
    studio, actions = _project_studio(tmp_path, [hold])
    with pytest.raises(ActionRefused, match="not_retryable"):
        asyncio.run(studio.retry_hold("c-x"))
    assert actions.calls == []


def test_cancel_stops_an_unfinished_project_only(tmp_path: Path) -> None:
    studio, _ = _project_studio(tmp_path, [ART_HOLD])
    sent: list[tuple[str, str]] = []

    async def cancel(workflow_id: str, reason: str) -> None:
        sent.append((workflow_id, reason))

    studio.cancel = cancel
    asyncio.run(studio.cancel_project(2, "wrong style"))
    assert sent == [("pipeline.now", "wrong style")]
    with pytest.raises(ActionRefused, match="project_finished"):
        asyncio.run(studio.cancel_project(1))


def test_the_picture_import_runs_on_its_own_with_a_time_estimate(tmp_path: Path) -> None:
    """Owner: the import looked stuck. It runs in the background; the project shows it
    running with an estimate (a quarter of the video's length) and then its result."""
    studio, actions = _project_studio(tmp_path, [ART_HOLD])

    async def run() -> dict[str, Any]:
        started: dict[str, Any] = await studio.import_thumbnails(PKG)
        assert studio.project(2)["working"]["kind"] == "import"
        await asyncio.gather(*studio._tasks)
        return started

    started = asyncio.run(run())
    assert started["state"] == "running"
    from plm_platform.dashboard.studio import RENDER_SECONDS_PER_VIDEO_SECOND
    assert started["expected_seconds"] == round(1425.8 * RENDER_SECONDS_PER_VIDEO_SECOND) + 60
    assert studio._imports[PKG]["state"] == "done"
    assert [c[1] for c in actions.calls] == ["c-art"]


def test_an_import_whose_resume_failed_is_only_resumed_the_second_time(
        tmp_path: Path) -> None:
    """Review 2026-11-26 #15: the import committed, then the resume failed; P6 refuses a
    second import (thumbnail_art_not_awaited), so the run was stuck. A package already
    ready_for_publish under a thumbnail hold is only resumed."""
    imported: list[str] = []
    studio, actions = _studio(tmp_path, [ART_HOLD], imported, status="ready_for_publish")
    result = asyncio.run(studio.import_thumbnails(PKG, wait=True))
    assert imported == [] and [c[1] for c in actions.calls] == ["c-art"]
    assert result["package"]["status"] == "ready_for_publish"


APPROVAL_HOLD = {"case_id": "c-ok", "reason_code": "PUBLISH_APPROVAL_AWAITED",
                 "reviewer_role": "production_owner",
                 "details": {"media_package_ids": [PKG]},
                 "pipeline": {"run_state": "HELD", "workflow_id": "pipeline.now"}}


def test_step_2_controls_show_when_a_reopened_package_has_nothing_running(
        tmp_path: Path) -> None:
    """Review 2026-11-26 #16: a failed or lost remake left the review with no Import
    button. Step 2 is open whenever the package waits for art and nothing runs."""
    studio, _ = _project_studio(tmp_path, [APPROVAL_HOLD])
    assert studio.project(2)["art_waiting"] is True  # remake lost (dashboard restarted)
    studio._remakes[PKG] = {"since": "t", "state": "failed", "error": "1024 px"}
    assert studio.project(2)["art_waiting"] is True
    studio._remakes[PKG] = {"since": "t", "state": "running", "error": None}
    assert studio.project(2)["art_waiting"] is False
    studio._remakes.clear()
    studio.store.packages = lambda experiment_id: [
        {"media_package_id": PKG, "status": "ready_for_publish"}]
    assert studio.project(2)["art_waiting"] is False


def test_a_running_render_is_not_the_owners_turn(tmp_path: Path) -> None:
    """Owner 2026-12-20: after new pictures in Request changes the project still said
    'your turn: review and approve' while the video was being made again."""
    studio, _ = _project_studio(tmp_path, [APPROVAL_HOLD])
    studio._remakes[PKG] = {"since": "t", "state": "running", "error": None}
    page = studio.project(2)
    listed = next(p for p in studio.projects() if p["number"] == 2)
    for shown in (page, listed):
        assert shown["label"] == "Working: making the video again with your new pictures"
        assert shown["your_turn"] is False and shown["problem"] is False
    studio._remakes[PKG] = {"since": "t", "state": "failed", "error": "1024 px"}
    assert studio.project(2)["label"] == "Waiting for you: review and approve"
    assert studio.project(2)["your_turn"] is True


def test_the_log_shows_the_studios_own_work_in_time_order() -> None:
    """Owner 2026-12-20: a picture change and the remake it started left no line in the
    status log, which only showed the workflow's own steps."""
    from plm_platform.dashboard.projects import with_studio_notes

    log = [{"at": "2026-12-20T08:58:15+00:00", "kind": "wait",
            "text": "Waiting for you: review and approval"}]
    notes = [{"at": "2026-12-20T09:25:24+00:00", "kind": "remake_done", "note": ""},
             {"at": "2026-12-20T09:04:43+00:00", "kind": "swap_art",
              "note": "pictures changed in the review"},
             {"at": "2026-12-20T09:30:00+00:00", "kind": "remake_failed",
              "note": "art_a: 1024 px wide"}]
    lines = with_studio_notes(log, notes)
    assert [line["text"] for line in lines] == [
        "Waiting for you: review and approval",
        "You changed the pictures; making the video again from picture A",
        "Video made again with your new pictures",
        "Making the video again failed"]
    assert lines[3]["kind"] == "problem" and lines[3]["detail"] == "art_a: 1024 px wide"


def test_studio_actions_read_holds_and_runs_off_the_event_loop(tmp_path: Path) -> None:
    """Review 2026-11-26 #20: the async actions did their DB / P6 reads on the event
    loop, so a slow source froze every poll and the video stream."""
    import threading

    other_run = {**APPROVAL_HOLD, "pipeline": {"run_state": "HELD",
                                               "workflow_id": "pipeline.other"}}
    studio, _ = _project_studio(tmp_path, [ART_HOLD, other_run])
    on_loop: list[str] = []
    holds, runs = studio.open_holds, studio.store.runs

    def watched(name: str, read: Any) -> Any:
        def call(*args: Any) -> Any:
            if threading.current_thread() is threading.main_thread():
                on_loop.append(name)
            return read(*args)
        return call

    studio.open_holds = watched("holds", holds)
    studio.store.runs = watched("runs", runs)
    studio.package = watched("package", studio.package)

    async def cancel(workflow_id: str, reason: str) -> None:
        return None

    studio.cancel = cancel

    async def run() -> None:
        await studio.replace_project_songs(2, ["cand_1"], "")
        await studio.reject("c-ok")
        await studio.cancel_project(2)
        with pytest.raises(ActionRefused):
            await studio.retry_hold("c-art")

    asyncio.run(run())
    assert on_loop == []


def test_start_takes_a_length_choice(tmp_path: Path) -> None:
    studio, _ = _studio(tmp_path, [])
    (tmp_path / "suno").mkdir()
    studio.paths = type(studio.paths)(music_inbox=studio.paths.music_inbox,
                                      art_inbox=studio.paths.art_inbox,
                                      grants_file=studio.paths.grants_file,
                                      suno_inbox=tmp_path / "suno")
    seen: list[str] = []

    async def start(provider: str, subgenre: str | None, avoid: tuple[str, ...],
                    length: str) -> dict[str, Any]:
        seen.append(length)
        return {}

    studio.start = start
    asyncio.run(studio.start_run("suno", None, "90_120m"))
    assert seen == ["90_120m"]
    with pytest.raises(ActionRefused, match="length_unknown"):
        asyncio.run(studio.start_run("suno", None, "5_10m"))
    # Owner 2026-11-23: any whole number of minutes from 20 to 120.
    asyncio.run(studio.start_run("suno", None, "95m"))
    assert seen[-1] == "95m"
    for bad in ("19m", "121m", "95", "95.5m"):
        with pytest.raises(ActionRefused, match="length_unknown"):
            asyncio.run(studio.start_run("suno", None, bad))


def test_start_previews_how_many_songs_each_length_asks_for() -> None:
    """From P3's own plan: 3.5-minute songs, enough for the minimum, plus 25% spares
    (20-30 min asked for 8 songs on 2026-11-09)."""
    from plm_platform.dashboard.studio import song_counts

    counts = song_counts()
    assert {b: counts[b]["songs"] for b in ("20_30m", "45_75m", "90_120m")} == {
        "20_30m": 8, "45_75m": 17, "90_120m": 33}
    assert {c["song_seconds"] for c in counts.values()} == {210}
    # Typed minutes: every whole minute from 20 to 120 (95 min plans from 90 min up).
    assert counts["95m"]["songs"] == 33 and counts["20m"]["songs"] == 8
    assert "19m" not in counts and "121m" not in counts


def test_studio_minutes_match_p3s_policy() -> None:
    """The Start box's limits are P3's allowed range, so P3 never refuses a typed length."""
    from experiments.genome.engine import default_template_library
    from plm_platform.dashboard.studio import MINUTES_RANGE

    allowed = default_template_library()._allowed
    assert MINUTES_RANGE == (allowed.min_seconds // 60, allowed.max_seconds // 60)


def test_youtube_counters_are_cached_and_a_failure_keeps_the_page(tmp_path: Path) -> None:
    studio, _ = _project_studio(tmp_path, [])
    calls: list[list[str]] = []

    def stats(ids: list[str]) -> dict[str, dict[str, int]]:
        calls.append(ids)
        if len(calls) > 1:
            raise RuntimeError("quota")
        return {"yt1": {"views": 12, "likes": 1}}

    studio.video_stats = stats
    assert studio._stats(["yt1"]) == {"yt1": {"views": 12, "likes": 1}}
    assert studio._stats(["yt1"]) == {"yt1": {"views": 12, "likes": 1}}  # cached
    assert len(calls) == 1
    studio._stats_cache = None
    assert studio._stats(["yt1"]) == {}  # YouTube failed: no numbers, no error


def test_a_failed_render_is_not_shown_as_done_pictures(tmp_path: Path) -> None:
    """Owner 2026-11-17: a render that failed QA never asked for pictures, yet the
    Pictures step said done. Only versions with an art job are pictures."""
    studio, _ = _project_studio(tmp_path, [])
    studio.store.packages = lambda experiment_id: [
        {"media_package_id": "mpkg_0000000000000bad", "status": "failed"}]
    studio.package = lambda package_id: {"status": "failed", "chapters": []}
    page = studio.project(2)
    assert page["art"] == []
    assert page["video"]["status"] == "failed" and page["video"]["has_video"] is False
