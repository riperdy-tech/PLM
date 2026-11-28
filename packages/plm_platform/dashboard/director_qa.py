"""Claude's plain reading of a P5 audio hold (variety plan 2026-11-28 §2.6).

When a run is held by one of P5's audio holds (:data:`QA_REASONS`), the project page
shows, next to the hold, what the check measured in plain words and what to listen for.
Claude reads only the hold's measurements (P5's findings and its musical and technical
checks for that evaluation, read from the shared database by the Studio) and writes the
explanation; code checks it (:func:`summary_problem`: length, no link, and no wording that
decides for the owner). Claude never decides and nothing here touches the hold: the
owner listens and answers it as before.

Stored once per case in ``<director folder>/qa/<case>.json``. Without a usable answer
(Claude off, slow, failing, or refused by the checks) P5's own finding messages and a
fixed listening hint for the hold are stored and shown instead.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Final

from .director import _URL, Director, DirectorUnavailable
from .director_jobs import (
    failure_reason,
    read_once,
    retry_if_transient,
    start_once,
    store_once,
    stored_path,
)

if TYPE_CHECKING:
    from pathlib import Path

    from .studio import Studio

__all__ = ["LISTEN_FOR", "QA_REASONS", "QA_SCHEMA", "qa_summary", "summary_problem"]

LISTEN_FOR: Final[dict[str, tuple[str, ...]]] = {
    "VOCAL_PRESENCE_SUSPECTED": (
        "Listen to the whole song on headphones for a sung, hummed or spoken voice.",
        ("A voice usually means the Instrumental switch was off: replace the song; a synth "
        "lead that bends its notes is not a voice.")),
    "STUCK_LOOP_SUSPECTED": (
        ("Listen for one short phrase repeating unchanged from start to end, like a clip "
        "pasted over and over."),
        ("A song that keeps a steady groove but changes its parts is fine; a frozen loop is "
        "not.")),
    "MEASUREMENT_UNAVAILABLE": (
        ("The check could not measure this song: play it from start to end and listen for "
        "silence, clicks, a cut-off ending or noise."),),
}
"""The template's listening hints, per hold."""
QA_REASONS: Final = frozenset(LISTEN_FOR)
EXPLANATION_LIMIT: Final = 700
HINT_LIMIT: Final = 200
_DECIDES: Final = re.compile(
    r"\b(?:clear(?:s|ed|ing)?\s+(?:the\s+|this\s+)?hold|safe\s+to\s+(?:publish|release|"
    r"approve|upload|use)|no\s+need\s+to\s+listen|ignore\s+(?:the|this)\s+(?:hold|warning)|"
    r"(?:is|are)\s+(?:a\s+)?false\s+(?:positive|alarm))\b", re.IGNORECASE)

QA_SYSTEM: Final = (
    "You explain to the owner of a YouTube channel of instrumental deep-focus electronic "
    "music why the automatic audio check held one song, in plain words for someone who is "
    "not an audio engineer, from the check's measurements only. Say what was measured, "
    "what the numbers mean against the hold's threshold and what can cause it; then list "
    "one to four things to listen for (which sound, where in the song) to decide. You never "
    "decide: the owner listens and decides, so never say the hold can be cleared or "
    "ignored, that the song is safe, or that it is a false alarm. The explanation has at "
    "most 700 characters, each thing to listen for at most 200, and no links. Answer only "
    "with the requested JSON.")

QA_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {"explanation": {"type": "string"},
                   "listen_for": {"type": "array", "items": {"type": "string"}}},
    "required": ["explanation", "listen_for"]}


def summary_problem(explanation: str, listen_for: list[str]) -> str | None:
    """Why Claude's reading cannot be shown, or ``None``."""
    if not explanation.strip():
        return "the explanation is empty"
    if len(explanation) > EXPLANATION_LIMIT:
        return f"the explanation is more than {EXPLANATION_LIMIT} characters"
    if not 1 <= len(listen_for) <= 4 or not all(x.strip() for x in listen_for):
        return "give one to four things to listen for"
    if any(len(x) > HINT_LIMIT for x in listen_for):
        return f"a thing to listen for is more than {HINT_LIMIT} characters"
    text = " ".join([explanation, *listen_for])
    if _URL.search(text):
        return "contains a URL"
    found = _DECIDES.search(text)
    if found:
        return f"decides for the owner ({found.group(0)!r})"
    return None


def _template(reason_code: str, measured: Mapping[str, Any]) -> tuple[str, list[str]]:
    messages = [str(f.get("message")) for f in measured.get("findings") or []
                if isinstance(f, Mapping) and f.get("message")
                and f.get("finding_code") in (reason_code, None)]
    explanation = " ".join(messages) or (
        f"P5 held this song ({reason_code.replace('_', ' ').lower()}).")
    return explanation[:EXPLANATION_LIMIT], list(LISTEN_FOR.get(reason_code, ()))


def _job(director: Director, key: str, path: Path, hold: Mapping[str, Any],
         measure: Callable[[], Mapping[str, Any]]) -> None:
    began = time.monotonic()
    reason_code = str(hold.get("reason_code"))
    base = {"case_id": hold.get("case_id"), "reason_code": reason_code,
            "at": director.clock.now().isoformat()}
    measured: Mapping[str, Any] = {}
    try:
        measured = measure()
        reply = director._ask(QA_SYSTEM, (
            f"The hold: {reason_code}\n\n"
            "The check's measurements for this song (P5's findings, musical and technical "
            "checks):\n"
            f"{json.dumps(measured, ensure_ascii=False, indent=1, default=str)[:8000]}"),
            QA_SCHEMA)
        explanation = " ".join(str(reply.answer.get("explanation") or "").split())
        listen = reply.answer.get("listen_for")
        hints = [" ".join(str(x).split()) for x in listen] if isinstance(listen, list) else []
        problem = summary_problem(explanation, hints)
        if problem is not None:
            raise DirectorUnavailable("refused", problem)
        stored = store_once(path, {**base, "written_by": "claude",
                                   "model": reply.model or director.model,
                                   "explanation": explanation, "listen_for": hints,
                                   "reason": None})
        director._log(what="qa_summary", key=key, ok=True, fallback=None,
                      model=reply.model or director.model, stored=stored,
                      seconds=round(time.monotonic() - began, 1))
    except Exception as exc:  # noqa: BLE001 - P5's own words are shown instead
        reason = failure_reason(exc)
        if retry_if_transient(director, key, exc):
            director._log(what="qa_summary", key=key, ok=False, fallback=reason,
                          model=director.model, retry=True)
            return
        explanation, hints = _template(reason_code, measured)
        try:
            store_once(path, {**base, "written_by": "template", "model": director.model,
                              "explanation": explanation, "listen_for": hints,
                              "reason": reason})
        except OSError:
            pass  # the log says why
        director._log(what="qa_summary", key=key, ok=False, fallback=reason,
                      model=director.model, seconds=round(time.monotonic() - began, 1))


def qa_summary(studio: Studio, hold: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The project page's reading of its P5 audio hold: the stored one, else
    ``thinking`` while it is written in the background; ``None`` for any other stop, or
    when the director is off or the measurements cannot be read."""
    if (hold is None or hold.get("reason_code") not in QA_REASONS
            or studio.qa_measurements is None or studio.director is None):
        return None
    case_id = str(hold.get("case_id"))
    path = stored_path(studio.director, "qa", re.sub(r"[^A-Za-z0-9_.-]", "_", case_id))
    if path is None:
        return None
    record = read_once(path)
    if record is None:
        director, key, measure = studio.director, f"qa:{case_id}", studio.qa_measurements
        details = dict(hold.get("details") or {})
        start_once(director, key, lambda: _job(director, key, path, hold,
                                               lambda: measure(details)))
        record = read_once(path)  # a job run at once (tests) has already stored it
        if record is None:
            return {"state": "thinking"} if director.writing(key) else None
    return {"state": "ready", **record}
