"""Claude's plain reading of a P5 audio hold (variety plan 2026-11-28 §2.6).

A fake runner stands in for the ``claude`` CLI. The summary is shown next to the hold,
stored once per case, falls back to P5's own messages, and never touches the hold.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from plm_platform.dashboard.director import DirectorUnavailable
from plm_platform.dashboard.director_qa import summary_problem

from tests.unit.test_dashboard_director import FakeRunner, _director, _log, _Store
from tests.unit.test_dashboard_studio import _studio

QA_HOLD = {"case_id": "case_qa_7", "reason_code": "VOCAL_PRESENCE_SUSPECTED",
           "reviewer_role": "qa_reviewer",
           "pipeline": {"run_state": "HELD", "workflow_id": "wf_1"},
           "details": {"candidate_id": "cand_7", "evaluation_id": "ev_7",
                       "quarantine_case_id": "qc_7"}}
MESSAGE = ("An instrumental track has a voice-like moving pitch in 41% of its frames (hold "
           "at 30%): listen for sung vocals (a forgotten Instrumental switch)")
MEASURED = {"candidate_id": "cand_7",
            "findings": [{"finding_code": "VOCAL_PRESENCE_SUSPECTED", "message": MESSAGE}],
            "musical_checks": [{"check_type": "identity_vocal_presence",
                                "segment": {"voice_like_share": 0.41, "hold_at_share": 0.3}}]}
GOOD = {"explanation": ("About 41% of the song has a pitch that glides like a voice; the "
                        "check holds from 30%. A lead synth that bends its notes can do "
                        "this too, so only listening can tell."),
        "listen_for": ["A sung or hummed line over the pads, mostly in the middle section",
                       "Breathy, word-like sounds rather than a synth's steady tone"]}


def _wired(tmp_path: Path, runner: Any, hold: dict[str, Any] = QA_HOLD) -> tuple[Any, Any]:
    studio, actions = _studio(tmp_path, [hold])
    studio.store = _Store()
    asked: list[Mapping[str, Any]] = []

    def measurements(details: Mapping[str, Any]) -> Mapping[str, Any]:
        asked.append(details)
        return MEASURED

    studio.qa_measurements = measurements
    studio.director = _director(tmp_path, runner)
    return studio, actions


@pytest.mark.parametrize(("answer", "why"), [
    (GOOD, None),
    ({**GOOD, "explanation": ""}, "empty"),
    ({**GOOD, "explanation": "x" * 701}, "700"),
    ({**GOOD, "listen_for": []}, "listen"),
    ({**GOOD, "listen_for": ["a"] * 5}, "listen"),
    ({**GOOD, "listen_for": ["x" * 201]}, "200"),
    ({**GOOD, "explanation": "It is safe to publish this song."}, "decide"),
    ({**GOOD, "explanation": "You can clear the hold."}, "decide"),
    ({**GOOD, "listen_for": ["Nothing; ignore this hold"]}, "decide"),
    ({**GOOD, "explanation": "See https://example.com"}, "url"),
])
def test_a_summary_is_checked(answer: dict[str, Any], why: str | None) -> None:
    problem = summary_problem(answer["explanation"], answer["listen_for"])
    if why is None:
        assert problem is None, problem
    else:
        assert problem is not None and why.lower() in problem.lower(), problem


def test_claude_explains_the_holds_measurements_once_per_case(tmp_path: Path) -> None:
    runner = FakeRunner(GOOD)
    studio, actions = _wired(tmp_path, runner)

    shown = studio.project(2)["qa_summary"]

    (call,) = runner.calls
    assert "VOCAL_PRESENCE_SUSPECTED" in call["prompt"] and "0.41" in call["prompt"]
    assert shown["state"] == "ready" and shown["written_by"] == "claude"
    assert shown["explanation"] == GOOD["explanation"]
    assert shown["listen_for"] == GOOD["listen_for"]
    assert actions.calls == []  # never clears (or touches) the hold
    stored = json.loads((tmp_path / "director" / "qa" / "case_qa_7.json").read_text(
        encoding="utf-8"))
    assert stored["model"] == "claude-test-model" and stored["reason_code"] == QA_HOLD[
        "reason_code"]
    studio.project(2)
    studio.director = _director(tmp_path, runner)
    assert studio.project(2)["qa_summary"]["explanation"] == GOOD["explanation"]
    assert len(runner.calls) == 1  # cached per case
    (entry,) = _log(tmp_path)
    assert entry["what"] == "qa_summary" and entry["ok"]


@pytest.mark.parametrize("failure", [
    DirectorUnavailable("timeout", "no answer in 180 s"),
    {**GOOD, "explanation": "Safe to publish, no need to listen."},
])
def test_without_a_usable_answer_p5s_own_words_are_shown(tmp_path: Path, failure: Any) -> None:
    runner = FakeRunner(failure)
    studio, _ = _wired(tmp_path, runner)
    shown = studio.project(2)["qa_summary"]
    assert shown["written_by"] == "template" and shown["reason"]
    assert MESSAGE in shown["explanation"]
    assert shown["listen_for"]  # the template's listening hints for this hold
    studio.project(2)
    assert len(runner.calls) == 1


def test_only_p5_audio_holds_get_a_summary(tmp_path: Path) -> None:
    runner = FakeRunner(GOOD)
    other = {**QA_HOLD, "case_id": "case_x", "reason_code": "STEP_PLATFORM_FAULT"}
    studio, _ = _wired(tmp_path, runner, other)
    assert studio.project(2)["qa_summary"] is None
    assert runner.calls == []


def test_the_project_page_never_waits_for_claude(tmp_path: Path) -> None:
    jobs: list[Any] = []
    studio, _ = _wired(tmp_path, FakeRunner(GOOD))
    studio.director.spawn = jobs.append
    assert studio.project(2)["qa_summary"] == {"state": "thinking"}
    jobs[0]()
    assert studio.project(2)["qa_summary"]["written_by"] == "claude"
