"""Claude's titles and description lines at the review (variety plan 2026-11-28 §2.3), and
the channel memory the thumbnail director reads (§2.4).

**Titles A/B/C and the description's first two lines.** When a package waits for the
owner's approval, one request per package asks Claude for three titles and the first two
description lines. Claude sees the video (sub-style, genre, world, concept, songs), P6's
template titles and lines, the owner's notes, and the channel's recent videos with their
titles, CTR, views, % viewed, the daily report's packaging verdict and the owner's notes
on them (channel memory). Every title is checked by code (:func:`title_problem`): at most
100 characters, the video's genre and a use word, no scene or hook opening, no artist,
"Official Mix", "Full Album", volume or lo-fi formula, no clickbait, claims or sleep words,
not like another of the three, and P6's own title check over channel memory
(:func:`media_factory.playlist.variation.title_conflicts`, the edit re-check's rule). Each
description line is checked by :func:`line_problem`; only lines 1 and 2 are ever replaced
(:func:`with_lines`), so the tracklist, chapters and AI notice stay as P6 wrote them.

Stored once in ``<director folder>/packaging/<package>.json`` (with P6's titles and lines
as the template, model, time and Claude's review); any failure stores the reason and the
review keeps P6's text. The review card shows the accepted titles as choices; the owner's
pick goes through the review's text edit, so P6 stores it and checks it again.

Accepted description lines go in at once (owner 2026-12-06: the lines were offered but
never picked, so every video kept P6's template text, which reads as mass-produced under
YouTube's inauthentic-content policy), through the same text edit, unless the description
no longer opens with P6's lines (the owner edited it first) or the package left the
review. The card says so and offers P6's lines back.

**Thumbnail prompts.** :func:`art_context` adds to the thumbnail director's brief what
channel memory knows of the last thumbnails (style, world, title, CTR) and the owner's
new-art notes; the thumbnail director's own checks are unchanged.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from ..channel_memory import VideoMemory, attach_notes
from .director import _CLAIM, _URL, Director, DirectorUnavailable, _artist_problem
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

__all__ = ["PACKAGING_SCHEMA", "PackagingBrief", "art_context", "line_problem",
           "packaging_prompt", "review_choices", "title_problem", "with_lines"]

TITLE_LIMIT: Final = 100
LINE_LIMIT: Final = 250
HISTORY: Final = 10
"""Recent uploads shown to Claude with their results."""
_WORD: Final = re.compile(r"[^\W_]+")
_USE_WORDS: Final = frozenset({
    "focus", "work", "working", "study", "studying", "coding", "code", "reading",
    "writing", "programming", "concentration", "productivity", "flow"})
_LENGTH: Final = re.compile(r"\b\d+\s*(?:hours?|hrs?|minutes?|mins?)\b", re.IGNORECASE)
_FEATURE: Final = re.compile(r"\bno\s+(?:lyrics|vocals)\b|\binstrumental\s+only\b",
                             re.IGNORECASE)
_NARROW: Final = re.compile(r"\b(?:coding|code|programming|programmers?|night\s+shift)\b",
                            re.IGNORECASE)
_OPENING: Final = re.compile(r"\s+[|·—–-]\s+|:\s+")
_FORMULAS: Final = (
    (re.compile(r"\bofficial\s+mix\b", re.IGNORECASE), 'uses the "Official Mix" formula'),
    (re.compile(r"\bfull\s+album\b", re.IGNORECASE), 'uses the "Full Album" formula'),
    (re.compile(r"\bvol(?:ume)?\.?\s*\d+|#\s*\d+", re.IGNORECASE),
     "uses a numbered-volume formula"),
    (re.compile(r"\blo-?\s?fi\b", re.IGNORECASE), "uses the lo-fi formula"),
)
_CLICKBAIT: Final = re.compile(
    r"\b(?:best|ever|ultimate|insane|crazy|secret|magic|miracle|guaranteed|instantly|"
    r"shocking|viral|must|you\s+won'?t)\b|[!?]", re.IGNORECASE)
_TIMESTAMP: Final = re.compile(r"\b\d{1,2}:\d{2}\b")


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


def _norm(text: str) -> str:
    return " ".join(_WORD.findall(text.lower().replace("&", " and ")))


def _has_genre(text: str, genre: str) -> bool:
    return f" {_norm(genre)} " in f" {_norm(text)} "


HOOK_WORDS: Final = 4
"""Words a title's opening hook may have ("Lock In — Deep Focus Electronic Music...")."""


def opens_with_hook(title: str, genre: str) -> bool:
    """Whether ``title`` opens with a hook: its part before the first separator names
    neither the function nor the genre nor the length."""
    opening = _OPENING.split(title, maxsplit=1)[0]
    return not (_has_genre(opening, genre) or _words(opening) & _USE_WORDS
                or _LENGTH.search(opening))


def title_problem(title: str, *, genre: str, conflicts: Callable[[str], Sequence[str]],
                  taken: Sequence[str] = (), hook_ok: bool = False) -> str | None:
    """Why a title of Claude's cannot be offered, or ``None``. ``conflicts`` is P6's title
    check over the channel's recent titles; ``taken``: titles already accepted.
    ``hook_ok``: the title may open with a short focus hook before the function and genre
    (outside review 2026-12-18: one of the three Test & Compare titles, for Browse and
    Suggested reach; the caller allows it while no accepted title has one)."""
    if not title.strip():
        return "is empty"
    if len(title) > TITLE_LIMIT:
        return f"is more than {TITLE_LIMIT} characters ({len(title)})"
    if "<" in title or ">" in title:
        return "has < or >, which YouTube refuses"
    if _URL.search(title):
        return "contains a URL"
    artist = _artist_problem(title)
    if artist:
        return artist
    claim = _CLAIM.search(title)
    if claim:
        return f"makes a claim or reads as sleep or meditation ({claim.group(0)!r})"
    for pattern, why in _FORMULAS:
        if pattern.search(title):
            return why
    bait = _CLICKBAIT.search(title)
    if bait:
        return f"uses a clickbait word ({bait.group(0)!r})"
    if _LENGTH.search(title):
        return "states the length (owner 2026-12-14: viewers see it already)"
    feature = _FEATURE.search(title)
    if feature:
        return f"states a feature ({feature.group(0)!r}; owner 2026-12-14: not in titles)"
    narrow = _NARROW.search(title)
    if narrow:
        return (f"names a narrow activity ({narrow.group(0)!r}); titles speak to the "
                "widest audience")
    if not _has_genre(title, genre):
        return f"does not name the genre {genre!r}"
    if not _words(title) & _USE_WORDS:
        return "names no use word (focus, deep work, studying, reading, writing...)"
    if opens_with_hook(title, genre):
        opening = _OPENING.split(title, maxsplit=1)[0]
        if not hook_ok:
            return "opens with a scene or hook, not the function, genre or length"
        if opening == title or len(opening.split()) > HOOK_WORDS:
            return (f"opens with a hook of more than {HOOK_WORDS} words, or with no "
                    "separator before the function and genre")
    from media_factory.metadata.packaging import title_skeleton

    for other in taken:
        if (len(_words(title) ^ _words(other)) <= 2
                or title_skeleton(title) == title_skeleton(other)):
            return f"is too like the title {other!r} offered with it"
    found = list(conflicts(title))
    return found[0] if found else None


def line_problem(line: str) -> str | None:
    """Why one of Claude's two description lines cannot be offered, or ``None``."""
    if not line.strip():
        return "is empty"
    if len(line) > LINE_LIMIT:
        return f"is more than {LINE_LIMIT} characters ({len(line)})"
    if "<" in line or ">" in line:
        return "has < or >, which YouTube refuses"
    if _TIMESTAMP.search(line):
        return "has a timestamp (the chapters stay in the tracklist)"
    if re.search(r"\btrack\s?list\b", line, re.IGNORECASE):
        return "mentions the tracklist (it stays below the two lines)"
    if _URL.search(line):
        return "contains a URL"
    if "#" in line:
        return "has a hashtag (the hashtags stay at the end)"
    claim = _CLAIM.search(line)
    if claim:
        return f"makes a claim or reads as sleep or meditation ({claim.group(0)!r})"
    return _artist_problem(line)


def with_lines(description: str, lines: Sequence[str]) -> str:
    """``description`` with its first two lines replaced and every other line kept."""
    return "\n".join([*lines, *description.split("\n")[2:]])


# -- the request ----------------------------------------------------------------------------

PACKAGING_SYSTEM: Final = (
    "You write the YouTube packaging text of one video of a channel of instrumental "
    "deep-focus electronic music for work and study: three title options (A, B, C, for "
    "YouTube's Test & Compare) and the first two lines of its description. The channel's "
    "goal is the widest audience, so titles speak to anyone who studies, works, reads or "
    "writes: never the length (no \"2 Hours\", \"48 Minutes\"), never \"No Lyrics\", "
    "\"No Vocals\" or \"Instrumental Only\", and never a narrow activity most viewers do "
    "not do (coding, programming, night shift). Titles lead with what the video is for "
    "and what it sounds like (the function and the genre), never a poetic scene line or "
    "story first; but one of the three (at most one) may open with a short focus hook "
    "of at most four words and a dash before the function and genre (e.g. \"Lock In — "
    "Deep Focus Electronic Music for Work & Study\"). Every title names the given genre exactly and at least one use "
    "word (focus, deep work, studying, reading, writing, working, concentration, "
    "productivity, flow), has at most 100 characters, no artist names or \"in the style "
    "of\", no \"Official Mix\", \"Full Album\", volume numbers or lo-fi, no clickbait "
    "(best, ever, ultimate, secret, exclamation or question marks), no claims (Hz, "
    "brainwaves, ADHD, memory, binaural, healing) and no sleep, relaxation or meditation "
    "words. The three titles use three different formats and differ clearly from each "
    "other and from the channel's recent titles (not one format with words swapped); "
    "lean towards what got clicked (higher CTR) and away from titles whose packaging "
    "verdict was poor; follow the owner's notes. Prefer broad everyday search words "
    "(Deep Focus, Study, Work, Reading, Concentration) over narrower or clunky template "
    "phrases like \"Writing & Learning\" or \"homework\". When chosen_picture is provided "
    "in Video, it describes the actual image shown on the thumbnail and throughout the "
    "video (letter, style_id, thumbnail_text, scene_prompt): description line 1 and any "
    "title hook must match that actual scene and mood, never an older visual_world or "
    "P6's template scene label (e.g. never write \"City Apartment Above the Lights\" "
    "when the chosen picture is a winter conservatory or studio desk). Description line 1: "
    "the scene, the length "
    "and the main search words; line 2: secondary search words and that there are no "
    "vocals. Each line one sentence of at most 250 characters, with no timestamps, links, "
    "hashtags or tracklist (those stay below the two lines unchanged). Answer only with "
    "the requested JSON. When the owner gives a theme for this video (e.g. Christmas / "
    "year-end), exactly one title names it with its strongest search word (Christmas) and "
    "the other two use a word that lasts past the holiday (Winter), so the test shows "
    "which works; the description lines mention the theme once.")

PACKAGING_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "titles": {"type": "array", "items": {"type": "string"}},
        "description_lines": {"type": "array", "items": {"type": "string"}},
        "review": {"type": "string"}},
    "required": ["titles", "description_lines", "review"]}


@dataclass(frozen=True, slots=True)
class PackagingBrief:
    genre: str
    direction: dict[str, Any]
    titles: list[str]
    """P6's titles (the template)."""
    lines: list[str]
    """The description's first two lines as P6 wrote them (the template)."""
    notes: list[str]
    history: list[dict[str, Any]]
    conflicts: Callable[[str], Sequence[str]]
    """P6's title check over channel memory (this package left out)."""
    theme: str = ""
    """The owner's theme typed at Start (owner 2026-12-21)."""


def packaging_prompt(brief: PackagingBrief) -> str:
    return (
        "Write three titles and the first two description lines of this video.\n\n"
        f"Video: {json.dumps(brief.direction, ensure_ascii=False)}\n\n"
        f"Genre to name in every title: {json.dumps(brief.genre)}\n\n"
        "P6's titles (from fixed formats; write your own): "
        f"{json.dumps(brief.titles, ensure_ascii=False)}\n\n"
        "The description's first two lines now (replace these two; when chosen_picture "
        "is given, describe that actual picture and ignore any older scene label here): "
        f"{json.dumps(brief.lines, ensure_ascii=False)}\n\n"
        f"The owner's notes on this video: {json.dumps(brief.notes, ensure_ascii=False)}\n\n"
        + (f"The owner's theme for this video: {json.dumps(brief.theme, ensure_ascii=False)}"
           "\n\n" if brief.theme else "") +
        "The channel's recent videos, newest first, with their YouTube results (ctr_pct: "
        "click-through rate in percent; packaging_verdict \"packaging\": the picture and "
        "title were shown but few clicked) and the owner's notes on them:\n"
        f"{json.dumps(brief.history, ensure_ascii=False, indent=1)}\n\n"
        "Return titles (three), description_lines (two) and review: one or two sentences "
        "on how the titles differ from each other and from the recent ones, and what you "
        "took from the results.")


def _results(row: VideoMemory, performance: Mapping[str, Any]) -> dict[str, Any]:
    results = row.results
    verdict = ((performance.get(row.youtube_video_id or "") or {}).get("verdict") or {})
    latest = verdict.get("latest") or {}
    ctr = None if results is None else results.click_through_rate
    return {"views": None if results is None else results.views,
            "impressions": None if results is None else results.impressions,
            "ctr_pct": None if ctr is None else round(ctr * 100, 2),
            "average_percentage_viewed": None if results is None
            else results.average_percentage_viewed,
            "packaging_verdict": latest.get("verdict")}


def _chosen_picture(studio: Studio, package_id: str) -> dict[str, str] | None:
    """The owner's chosen thumbnail/video picture from ``pick.txt`` and ``job.json``."""
    inbox = studio.paths.art_inbox
    if inbox is None:
        return None
    folder = inbox / package_id
    job_path = folder / "job.json"
    if not job_path.is_file():
        return None
    try:
        job = json.loads(job_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(job, Mapping):
        return None
    pick_path = folder / "pick.txt"
    letter = "A"
    if pick_path.is_file():
        try:
            raw = pick_path.read_text(encoding="utf-8").strip().upper()
            if raw in ("A", "B", "C"):
                letter = raw
        except OSError:
            pass
    variants = job.get("variants")
    if not isinstance(variants, list) or not variants:
        return None
    want_key = f"art_{letter.lower()}"
    chosen_variant = next(
        (v for v in variants
         if isinstance(v, Mapping) and str(v.get("variant_key") or "").lower() == want_key),
        None)
    if chosen_variant is None:
        idx = {"A": 0, "B": 1, "C": 2}[letter]
        if idx < len(variants) and isinstance(variants[idx], Mapping):
            chosen_variant = variants[idx]
    if chosen_variant is None:
        return None
    out: dict[str, str] = {"letter": letter}
    for src, dst in (("style_id", "style_id"), ("text", "thumbnail_text"),
                     ("prompt", "scene_prompt")):
        val = str(chosen_variant.get(src) or "").strip()
        if val:
            out[dst] = val
    return out if len(out) > 1 else None


def _brief(studio: Studio, case: Mapping[str, Any], package_id: str,
           pkg: Mapping[str, Any]) -> PackagingBrief:
    """What Claude reads (in the background, never on a request)."""
    from media_factory.metadata.packaging import genre_for, scene_for
    from media_factory.playlist.variation import (
        history_from_memory,
        title_conflicts,
        variation_policy,
    )

    workflow_id = (case.get("pipeline") or {}).get("workflow_id")
    run: Mapping[str, Any] = next(
        (r for r in studio.store.runs() if r.get("workflow_id") == workflow_id),
        {}) if studio.store is not None else {}
    report = pkg.get("render_report")
    variation = (report or {}).get("variation") if isinstance(report, Mapping) else None
    variation = variation if isinstance(variation, Mapping) else {}
    meta = (pkg.get("metadata_candidates") or [{}])[0]
    world = variation.get("visual_world") or run.get("visual_world")
    concept = str(variation.get("concept") or "")
    notes = studio.notes()
    rows = attach_notes(studio._recent_videos(), notes)
    uploaded = [r for r in rows if r.uploaded and r.media_package_id != package_id][:HISTORY]
    performance: Mapping[str, Any] = {}
    ids = [r.youtube_video_id for r in uploaded if r.youtube_video_id]
    if studio.performance is not None and ids:
        try:
            performance = studio.performance(ids)
        except Exception:  # noqa: BLE001 - the titles are still written without verdicts
            performance = {}
    history = [{"title": r.title, "other_titles": [t for t in r.titles if t != r.title],
                "sub_style": r.subgenre, "world": r.visual_world,
                "published": r.at.date().isoformat(), **_results(r, performance),
                "owner_notes": [str(n.get("note")) for n in r.notes][-3:]}
               for r in uploaded]
    albums = [a for a in history_from_memory(rows) if a.media_package_id != package_id]
    policy = variation_policy(studio.windows)
    release = pkg.get("release_manifest_id")

    def conflicts(title: str) -> list[str]:
        return title_conflicts(title, albums, policy=policy,
                               current_release_manifest_id=None if release is None
                               else str(release))

    chapters = pkg.get("chapters") or []
    seconds = pkg.get("video_duration_seconds")
    chosen = _chosen_picture(studio, package_id)
    direction: dict[str, Any] = {"sub_style": run.get("style")}
    if chosen is not None and chosen.get("scene_prompt"):
        direction["chosen_picture"] = chosen
    else:
        direction["visual_world"] = world
        direction["scene"] = scene_for(world, concept)
        if chosen is not None:
            direction["chosen_picture"] = chosen
    direction.update({
        "concept": concept or None,
        "length_minutes": round(float(seconds) / 60) if seconds else None,
        "song_titles": [c.get("title") for c in chapters][:20],
    })
    return PackagingBrief(
        genre=genre_for(run.get("style")),
        direction=direction,
        titles=[str(c.get("title")) for c in pkg.get("metadata_candidates") or []
                if c.get("title")],
        lines=str(meta.get("description") or "").split("\n")[:2],
        notes=[str(n.get("note")) for n in notes
               if (workflow_id and n.get("workflow_id") == workflow_id)
               or n.get("media_package_id") == package_id],
        history=history, conflicts=conflicts, theme=studio.run_theme(run))


def _job(director: Director, key: str, path: Path,
         prepare: Callable[[], PackagingBrief],
         apply: Callable[[list[str], list[str]], str | None] | None = None) -> None:
    """``apply(template lines, Claude's lines)`` puts accepted lines in the description;
    it returns why it did not (``None``: done)."""
    began = time.monotonic()
    brief: PackagingBrief | None = None
    try:
        brief = prepare()
        reply = director._ask(PACKAGING_SYSTEM, packaging_prompt(brief), PACKAGING_SCHEMA)
        titles, lines = reply.answer.get("titles"), reply.answer.get("description_lines")
        if not isinstance(titles, list) or not isinstance(lines, list):
            raise DirectorUnavailable("invalid_answer", "no list of titles or lines")
        accepted: list[str] = []
        refused: dict[str, str] = {}
        for n, letter in enumerate("ABC"):
            title = " ".join(str(titles[n]).split()) if n < len(titles) else ""
            problem = ("no title from Claude" if not title else
                       title_problem(title, genre=brief.genre, conflicts=brief.conflicts,
                                     taken=accepted, hook_ok=not any(
                                         opens_with_hook(t, brief.genre) for t in accepted)))
            if problem is None:
                accepted.append(title)
            else:
                refused[letter] = problem
        cleaned = [" ".join(str(x).split()) for x in lines]
        if len(cleaned) != 2:
            lines_refused: str | None = f"Claude gave {len(cleaned)} lines, not 2"
        elif len(brief.lines) < 2:
            lines_refused = "the description has no two opening lines to replace"
        else:
            lines_refused = next((f"line {n + 1} {p}" for n, line in enumerate(cleaned)
                                  if (p := line_problem(line))), None)
        not_applied: str | None = "not tried"
        if lines_refused is None and apply is not None:
            try:
                not_applied = apply(brief.lines, cleaned)
            except Exception as exc:  # noqa: BLE001 - the lines stay a choice
                not_applied = f"{type(exc).__name__}: {exc}"[:300]
        record = {"written_by": "claude" if accepted or lines_refused is None else "template",
                  "model": reply.model or director.model,
                  "at": director.clock.now().isoformat(), "titles": accepted,
                  "refused": refused,
                  "description_lines": cleaned if lines_refused is None else None,
                  "lines_refused": lines_refused,
                  "lines_applied": lines_refused is None and not_applied is None,
                  "lines_not_applied": None if lines_refused is not None else not_applied,
                  "review": " ".join(str(reply.answer.get("review") or "").split())[:600],
                  "reason": None,
                  "template": {"titles": brief.titles, "description_lines": brief.lines}}
        stored = store_once(path, record)
        director._log(what="packaging", key=key, ok=True, fallback=None, model=record["model"],
                      accepted=len(accepted), refused=refused, lines_refused=lines_refused,
                      stored=stored, seconds=round(time.monotonic() - began, 1))
    except Exception as exc:  # noqa: BLE001 - every failure keeps P6's text
        reason = failure_reason(exc)
        if retry_if_transient(director, key, exc):
            director._log(what="packaging", key=key, ok=False, fallback=reason,
                          model=director.model, retry=True)
            return
        try:
            store_once(path, {"written_by": "template", "model": director.model,
                              "at": director.clock.now().isoformat(), "titles": [],
                              "refused": {}, "description_lines": None,
                              "lines_refused": None, "review": None, "reason": reason,
                              "template": None if brief is None else {
                                  "titles": brief.titles, "description_lines": brief.lines}})
        except OSError:
            pass  # the log says why
        director._log(what="packaging", key=key, ok=False, fallback=reason,
                      model=director.model, accepted=0,
                      seconds=round(time.monotonic() - began, 1))


def _view(record: Mapping[str, Any], description: str) -> dict[str, Any]:
    lines = record.get("description_lines")
    template = (record.get("template") or {}).get("description_lines")
    long_enough = len(description.split("\n")) > 2
    return {"state": "ready",
            **{k: record.get(k) for k in ("written_by", "titles", "refused",
                                          "description_lines", "lines_refused", "review",
                                          "model", "at", "reason", "lines_applied",
                                          "lines_not_applied")},
            "description": (with_lines(description, lines)
                            if lines and long_enough else None),
            "template_lines": template,
            "template_description": (with_lines(description, template)
                                     if template and long_enough else None)}


def _apply_lines(studio: Studio, case_id: str, package_id: str, template: list[str],
                 lines: list[str]) -> str | None:
    """Claude's two lines in the package's description through the review's text edit;
    why not (``None``: done)."""
    pkg = studio.package(package_id)
    if pkg.get("status") != "ready_for_publish":
        return "the video left the review"
    description = str(((pkg.get("metadata_candidates") or [{}])[0]).get("description") or "")
    if description.split("\n")[:2] != list(template):
        return "the description was changed first"
    studio.edit_text(case_id, package_id, title=None,
                     description=with_lines(description, lines), tags=None,
                     note="Claude's description lines put in (P6's lines offered back)")
    return None


def review_choices(studio: Studio, case: Mapping[str, Any], package_id: str,
                   pkg: Mapping[str, Any]) -> dict[str, Any] | None:
    """The review card's Claude choices for one package: the stored answer, else
    ``thinking`` while it is asked in the background (only for a package in review);
    ``None``: the director is off, or nothing was asked."""
    path = stored_path(studio.director, "packaging", package_id)
    if path is None or studio.director is None:
        return None
    description = str(((pkg.get("metadata_candidates") or [{}])[0]).get("description") or "")
    record = read_once(path)
    if record is None and pkg.get("status") == "ready_for_publish":
        director, key = studio.director, f"packaging:{package_id}"
        case_id = str(case.get("case_id"))
        start_once(director, key, lambda: _job(
            director, key, path, lambda: _brief(studio, case, package_id, pkg),
            lambda template, lines: _apply_lines(studio, case_id, package_id, template,
                                                 lines)))
        record = read_once(path)  # a job run at once (tests) has already stored it
        if record is None:
            return {"state": "thinking"} if director.writing(key) else None
    return None if record is None else _view(record, description)


# -- the thumbnail director's brief (§2.4) --------------------------------------------------


def art_context(studio: Studio, run: Mapping[str, Any], package_id: str) -> dict[str, Any]:
    """What the thumbnail director adds to its brief: channel memory's last thumbnails
    (style, world, title, CTR) and the owner's new-art notes (this video's first)."""
    rows = [r for r in studio._recent_videos()
            if r.uploaded and r.media_package_id != package_id][:studio.windows.world]
    notes = [n for n in studio.notes() if n.get("kind") == "new_art"]
    mine = [str(n.get("note")) for n in notes if n.get("media_package_id") == package_id
            or (run.get("workflow_id") and n.get("workflow_id") == run.get("workflow_id"))]
    others = [str(n.get("note")) for n in notes if str(n.get("note")) not in mine][-5:]
    return {
        "recent_thumbnails": [
            {"title": r.title, "thumbnail_style": r.thumbnail_style,
             "visual_world": r.visual_world,
             "ctr_pct": None if r.results is None or r.results.click_through_rate is None
             else round(r.results.click_through_rate * 100, 2)} for r in rows],
        "owner_new_art_requests_for_this_video": mine,
        "owner_new_art_requests_on_earlier_videos": others}
