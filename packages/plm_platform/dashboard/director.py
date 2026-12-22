"""The Claude director: Claude's judgment in the owner's song prompts (owner 2026-11-27).

The locally installed Claude Code CLI runs headless (``claude -p``, JSON schema output,
no tools, no session, from an empty temporary folder so no project context is loaded):

* **Style (Claude advises, the owner chooses).** The Start menu shows Claude's suggested
  sub-style, from P2's available list only, with a one-line reason, worked out from the
  last videos (style, title, prompts, YouTube counters). Computed in the background and
  cached: the Start page never waits on Claude.
* **Song prompts ("free wording, checked").** When a run's song sheets appear (P4's
  ``<inbox>/<track>.prompts.txt`` with the texts recorded in ``<track>.songs.json``), one
  request per video asks Claude for every song's Styles (Suno) or Prompt (Flow Music)
  text in its own words, keeping P3's fixed facts (tempo, key, mood, length,
  instrumental), with a short review of the variety from song to song and from the last
  videos. Every text is checked (:func:`styles_problem`); a song whose text fails keeps
  the template text. Claude unavailable, slow, out of usage or answering nonsense: every
  template text is kept and the run is never blocked.
* **Stored once.** An accepted text replaces the song's ``lines`` in ``songs.json`` (the
  template is kept as ``template_prompt`` and ``template_lines``), the record says
  ``written_by`` with model, time and review, and the sheet is re-rendered. P4 renders a
  song from its recorded ``lines``, so its later re-renders keep Claude's text. A record
  that says ``written_by`` is never written again.
* **Thumbnail prompts (owner 2026-11-28: the three prompts repeated video to video).**
  When a package waits for its pictures, one request per package asks Claude for A, B
  and C's image prompts: a new scene in each variant's look (P6 chose the looks; A's is
  the one P2 tests), fitting the video's songs, with its own phrase, unlike the recent
  videos' pictures. Each is checked (:func:`art_problem`). Since guide 2026-12-18 a
  prompt is the scene only (no text in the image, no rules appended; the rules go to
  Claude as context) and names the ``text_zone`` where the import draws the phrase.
  Stored once in the job's ``job.json`` (template kept
  as ``template_prompt`` and ``template_text``) and ``PROMPTS.md``; a job with an image
  already saved is never rewritten.
* **Video brief at Start (variety plan 2026-11-28 §2.1).** The style suggestion grew into
  a brief: sub-style (P2's list), world, thumbnail style and motion profile (P3's lists
  for focus, minus what the recent videos used), a one-sentence concept and what to do
  differently, from channel memory (the last videos with their results, verdicts and
  notes) and the latest daily reflection. Each part is checked (:func:`check_brief`); a
  refused part is left out. The owner clicks "Use Claude's brief" and P3 checks it again.
* **Daily reflection (§2.5).** Once a day Claude reads every live video's results against
  the channel's own median and returns what the next videos should keep and change, with
  evidence (:func:`check_reflection`), stored once per day in
  ``data/director/reflections.jsonl`` and fed to the next brief. Read-only.
* **Housekeeping (§1.7).** The brief is kept in ``data/director/cache.json``
  (``PLM_STUDIO_DIRECTOR_CACHE``) across restarts; at most ``PLM_STUDIO_DIRECTOR_DAILY_CAP``
  (default 40) Claude calls a day, counted in the log; tokens and cost are logged when the
  CLI reports them; a song or picture request that failed for a transient reason
  (:data:`TRANSIENT`) is asked again on a later pass instead of closing the record.
* **Off switch.** ``PLM_STUDIO_DIRECTOR=off``. Every call is logged to
  ``data/director/log.jsonl`` (``PLM_STUDIO_DIRECTOR_LOG``).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Final

from ..clock import Clock, SystemClock
from ..dotenv import load_env_file

__all__ = [
    "LANE_INSTRUMENTS",
    "TRANSIENT",
    "ArtBrief",
    "ArtVariant",
    "Brief",
    "BriefBounds",
    "Director",
    "DirectorUnavailable",
    "Facts",
    "Reply",
    "Song",
    "album_variety_problems",
    "art_job_open",
    "art_problem",
    "brief_schema",
    "check_brief",
    "check_reflection",
    "claude_argv",
    "claude_command",
    "cli_runner",
    "concept_problem",
    "direction_of",
    "director_from_env",
    "exclude_problem",
    "latest_reflection",
    "lyrics_problem",
    "parse_cli_output",
    "playlist_blueprint",
    "recent_art",
    "recorded_prompts",
    "reflection_for",
    "styles_problem",
    "waiting_songs",
]

SWITCH_VAR: Final = "PLM_STUDIO_DIRECTOR"
MODEL_VAR: Final = "PLM_STUDIO_DIRECTOR_MODEL"
LOG_VAR: Final = "PLM_STUDIO_DIRECTOR_LOG"
CACHE_VAR: Final = "PLM_STUDIO_DIRECTOR_CACHE"
CAP_VAR: Final = "PLM_STUDIO_DIRECTOR_DAILY_CAP"
REFLECTIONS_VAR: Final = "PLM_STUDIO_DIRECTOR_REFLECTIONS"
DEFAULT_MODEL: Final = "sonnet"
DEFAULT_LOG: Final = "data/director/log.jsonl"
DEFAULT_CACHE: Final = "data/director/cache.json"
DEFAULT_REFLECTIONS: Final = "data/director/reflections.jsonl"
DEFAULT_DAILY_CAP: Final = 40
"""Claude calls a day (the plan's owner decision 4: suggested 40)."""
RETRY_TRANSIENT_SECONDS: Final = 900.0
"""A request that failed for a transient reason is asked again after 15 minutes."""
TRANSIENT: Final = frozenset({"timeout", "claude_error", "claude_not_installed",
                              "claude_not_runnable", "not_available", "cap_reached"})
"""Fallback reasons that may pass (a slow answer, a usage limit, the CLI missing for a
while, the daily cap): the record stays open and is asked again later. A refused or
nonsense answer is not transient: its record is closed with the template."""
TIMEOUT_SECONDS: Final = 360.0
RETRY_SUGGESTION_SECONDS: Final = 1800.0
"""A failed style suggestion is asked again after half an hour at the earliest."""
MOODS: Final = ("focused", "calm", "dreamy", "hopeful", "uplifting")
"""The focus identity's moods (P3's ``mood_limits`` for focus_electronic)."""
TEXT_LIMIT: Final = 1000
"""Characters Suno's Styles box takes (P4's ``STYLES_LIMIT``)."""
RECENT_VIDEOS: Final = 3


class DirectorUnavailable(Exception):
    """Claude gave no usable answer; ``reason`` is a short code, ``detail`` why."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason, self.detail = reason, detail


@dataclass(frozen=True, slots=True)
class Reply:
    answer: dict[str, Any]
    model: str
    usage: dict[str, int] | None = None
    """Token counts the CLI reported (input, output, cache read and creation)."""
    cost_usd: float | None = None


Runner = Callable[[str, str, Mapping[str, Any], float], Reply]
"""``(system prompt, prompt, JSON schema, timeout seconds) -> Reply``; raises
:class:`DirectorUnavailable`."""


# -- the CLI ---------------------------------------------------------------------------------


def claude_command() -> list[str] | None:
    """The ``claude`` executable. On Windows npm installs a ``claude.cmd`` wrapper around
    a native ``claude.exe``; the exe is called directly, so no argument (the JSON schema)
    goes through ``cmd.exe``'s quoting."""
    found = shutil.which("claude")
    if found is None:
        return None
    path = Path(found)
    if path.suffix.lower() in (".cmd", ".bat", ".ps1"):
        native = path.parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        if native.is_file():
            return [str(native)]
        if path.suffix.lower() == ".ps1":
            return None
    return [str(path)]


def claude_argv(command: Sequence[str], model: str, system: str,
                schema: Mapping[str, Any]) -> list[str]:
    """Headless, one answer as JSON matching ``schema``, no tools, no saved session, no
    CLAUDE.md, skills, plugins, hooks or MCP servers (``--safe-mode``); the prompt goes in
    on stdin."""
    return [*command, "-p", "--output-format", "json",
            "--json-schema", json.dumps(schema, separators=(",", ":")),
            "--model", model, "--tools", "", "--no-session-persistence", "--safe-mode",
            "--strict-mcp-config", "--system-prompt", system]


def parse_cli_output(stdout: str, returncode: int, stderr: str) -> Reply:
    """The structured answer of ``claude -p --output-format json``."""
    try:
        out = json.loads(stdout)
    except ValueError:
        raise DirectorUnavailable("invalid_json", (stdout or stderr).strip()[:300]) from None
    if isinstance(out, list):  # an event list: the result is the last one
        out = next((e for e in reversed(out) if isinstance(e, dict)
                    and e.get("type") == "result"), {})
    if not isinstance(out, dict):
        raise DirectorUnavailable("invalid_json", "not a JSON object")
    if out.get("is_error") or returncode != 0:
        raise DirectorUnavailable("claude_error", str(out.get("result") or stderr
                                                      or out.get("subtype"))[:300])
    answer = out.get("structured_output")
    if answer is None and isinstance(out.get("result"), str):
        try:
            answer = json.loads(out["result"])
        except ValueError:
            answer = None
    if not isinstance(answer, dict):
        raise DirectorUnavailable("invalid_json", "no structured answer")
    models = out.get("modelUsage")
    # The CLI may list a small helper model too: the answer is the one that wrote most.
    model = max(models, key=lambda m: (models[m] or {}).get("outputTokens") or 0
                if isinstance(models[m], dict) else 0) if isinstance(models, dict) and models else ""
    usage = out.get("usage")
    tokens = ({k: v for k, v in usage.items() if k.endswith("tokens")
               and isinstance(v, int) and not isinstance(v, bool)}
              if isinstance(usage, dict) else {})
    cost = out.get("total_cost_usd")
    return Reply(answer, str(model), usage=tokens or None,
                 cost_usd=float(cost) if isinstance(cost, (int, float))
                 and not isinstance(cost, bool) else None)


def cli_runner(model: str, *, command: Sequence[str] | None = None,
               run: Callable[..., Any] = subprocess.run) -> Runner:
    """The real runner: the ``claude`` CLI in an empty temporary folder."""
    def ask(system: str, prompt: str, schema: Mapping[str, Any], timeout: float) -> Reply:
        exe = list(command) if command else claude_command()
        if not exe:
            raise DirectorUnavailable("claude_not_installed", "no claude on PATH")
        with tempfile.TemporaryDirectory(prefix="plm-director-") as cwd:
            try:
                done = run(claude_argv(exe, model, system, schema), input=prompt,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, cwd=cwd, check=False)
            except subprocess.TimeoutExpired:
                raise DirectorUnavailable("timeout", f"no answer in {timeout:.0f} s") from None
            except OSError as exc:
                raise DirectorUnavailable("claude_not_runnable", str(exc)) from exc
        return parse_cli_output(done.stdout or "", done.returncode, done.stderr or "")

    return ask


# -- the checks ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Facts:
    """P3's facts of one song, which Claude's text must not change."""

    bpm: int | None
    key: str | None
    """A named key (``"D minor"``), or ``None`` when the spec names none."""
    moods: tuple[str, ...]
    seconds: int | None
    instrumental: bool


_VOCAL: Final = (r"vocals?|vocalists?|singers?|singing|sung|lyrics?|rap|rapping|rappers?|"
                 r"choirs?|choral|chants?|chanting|a\s?cappella|acapella|spoken\s+word")
_VOCAL_LIST: Final = (rf"(?:{_VOCAL})(?:\s*(?:/|\bor\b|\band\b|\bnor\b)\s*(?:{_VOCAL})"
                      rf"|\s*,\s*no\s+(?:{_VOCAL}))*")
"""``vocals or lyrics``, ``vocals, no choir``: a comma needs its own ``no``."""
_VOCAL_NEGATED: Final = re.compile(
    rf"\b(?:no|without|free\s+of|zero|never)\s+(?:[a-z-]+\s+){{0,2}}?{_VOCAL_LIST}\b"
    rf"|\b(?:{_VOCAL})[-\s]free\b", re.IGNORECASE)
_VOCAL_WORD: Final = re.compile(rf"\b(?:{_VOCAL})\b", re.IGNORECASE)
_INSTRUMENTAL: Final = re.compile(r"\binstrumental\b", re.IGNORECASE)
_OFF_MOODS: Final = ("dark", "sad", "melancholic", "melancholy", "gloomy", "somber",
                     "sombre", "aggressive", "angry", "tense", "ominous", "sinister", "eerie",
                     "haunting", "epic", "euphoric", "frantic", "anxious", "depressing",
                     "scary", "romantic", "sensual", "nostalgic", "mysterious", "moody")
_OFF_MOOD: Final = re.compile(rf"\b({'|'.join(_OFF_MOODS)})\b", re.IGNORECASE)
_NEGATED_WORD: Final = re.compile(r"\b(?:no|not|without|never|avoid(?:ing)?)\s+(?:[a-z-]+\s+)?"
                                  rf"(?:{'|'.join(_OFF_MOODS)})\b", re.IGNORECASE)
_MOOD_BEFORE: Final = re.compile(r"\b([a-z-]+)\s+mood\b", re.IGNORECASE)
_MOOD_LIST: Final = re.compile(r"\bmoods?:\s*([a-z-]+(?:\s*(?:/|&|\band\b)\s*[a-z-]+)*)",
                               re.IGNORECASE)
_NOT_A_MOOD: Final = frozenset({"a", "an", "the", "its", "their", "overall", "general",
                                "same", "this", "that", "of", "and", "steady", "consistent"})
_BPM: Final = re.compile(r"\b(\d{2,3})\s*-?\s*(?:bpm|beats per minute)\b", re.IGNORECASE)
_KEY: Final = re.compile(r"\b([A-G])(#|♯|b|♭|-sharp|-flat| sharp| flat)?[\s_-]*"
                         r"((?i:major|minor|maj|min))\b")
_SECONDS: Final = re.compile(r"\b(\d{2,4})\s*-?\s*(?:seconds?|secs?)\b", re.IGNORECASE)
_MINUTES: Final = re.compile(r"\b(\d+(?:\.\d+)?)\s*-?\s*(?:minutes?|mins?)\b", re.IGNORECASE)
_URL: Final = re.compile(r"https?://|\bwww\.|\b[a-z0-9-]+\.(?:com|net|org|io|fm|co|ai)\b",
                         re.IGNORECASE)
_ARTIST: Final = (re.compile(r"\b(?:in the style of|style of|inspired by|reminiscent of|"
                             r"sounds? like|feat\.|featuring)\b", re.IGNORECASE),
                  re.compile(r"\b(?:[Ll]ike|[àa] la)\s+(?:the\s+)?[A-Z]"))
STYLES_MAX: Final = 300
"""Characters of a Suno Styles text (Claude is asked for 120-250; outside review
2026-12-18: a short list of concrete tags, not a description)."""
_ABSENCE: Final = re.compile(
    r"\b(?:no|without)\s+(?:vocals?|drums?)\b|\bfocus\s+music\b|\bbackground\s+listening\b"
    r"|\bnothing\s+that\s+grabs\b", re.IGNORECASE)
"""Words Suno v6 reads as something to add (a "no vocals" in Styles brings vocals) or as
generic muzak ("focus music"): never in a Styles text (outside review 2026-12-18)."""
_ENDS_INSTRUMENTAL: Final = re.compile(r"\binstrumental\s*\.?\s*\Z", re.IGNORECASE)
_NOVELTY: Final = (
    "pan flute", "music box", "tin whistle", "steel drum", "french horn", "flute",
    "trumpet", "trombone", "clarinet", "oboe", "bassoon", "saxophone", "sax", "xylophone",
    "glockenspiel", "vibraphone", "marimba", "kalimba", "celesta", "celeste", "handpan",
    "mellotron", "violin", "viola", "cello", "harp", "accordion", "harmonica", "banjo",
    "ukulele", "sitar", "koto", "shakuhachi", "didgeridoo", "bagpipes", "organ",
    "wurlitzer", "rhodes", "piano", "guitar")
"""Instruments a song text may name only when this video's template texts name them:
Claude once gave one video 27 leads (pan flute, trumpet, xylophone...), so a video keeps
its sub-style's own instruments (outside review 2026-12-18)."""
_NOVELTY_WORD: Final = re.compile(
    r"\b(" + "|".join(re.escape(term) for term in sorted(_NOVELTY, key=len, reverse=True))
    + r")(?:e?s)?\b", re.IGNORECASE)
"""Longest first, so "pan flute" is one match and its "flute" is not counted again."""


def instruments_named(text: str) -> set[str]:
    """The :data:`_NOVELTY` instruments ``text`` names (``"pan flute"``, not ``"flute"``)."""
    return {found.group(1).lower() for found in _NOVELTY_WORD.finditer(text)}


BATCH_SIZE: Final = 10
"""Songs sent to Claude per request (chunking 20 songs into 2x10 improves variety and
prevents timeouts)."""
LANE_INSTRUMENTS: Final = ("rhodes", "piano", "vibraphone", "harp", "guitar", "organ")
"""Core warm/electronic instruments shared across the 5 contrasting playlist lanes."""
SEASONAL_SOUNDS: Final = ("celesta", "celeste", "glockenspiel", "music box",
                           *LANE_INSTRUMENTS)
"""Warm holiday keys and bell sounds a winter or Christmas theme lets a song add (owner
2026-12-21 pivot: Christmas-first base cooked in our futuristic chill electronic style)."""
_SEASONAL_SOUND: Final = re.compile(
    r"\b(?:celesta|celeste|glockenspiel|music[\s-]?box(?:es)?|sleigh[\s-]?bells?|"
    r"chimes?|bell\s+synth)\b", re.IGNORECASE)
"""What counts as a song's bell sound (1 to 2 allowed for a winter/Christmas theme)."""
_PERCUSSIVE_BELL: Final = re.compile(r"\b(?:sleigh[\s-]?bells?|jingle\w*|chimes?)\b",
                                     re.IGNORECASE)
"""Bells Suno hears as percussion: not in a song that excludes drums and percussion."""
_MUSIC_BOX: Final = re.compile(r"\bmusic[\s-]?box(?:es)?\b", re.IGNORECASE)
_CHOPS: Final = re.compile(r"\bchops?\b", re.IGNORECASE)
"""Pitched synth chops: Suno v6 hears future garage's vocal chops in them and adds voice
snippets even with vocals excluded (Gemini review 2026-12-21)."""
_VISUAL_WORD: Final = re.compile(
    r"\b(?:glow\w*|[a-z]+-glow|candle\w*|[a-z]+-lit|frost\w*|moonlit|lamplit|sunlit|"
    r"starlit|neon|amber)\b", re.IGNORECASE)
"""Light and picture words: Suno answers to sound words, not lighting (Gemini review
2026-12-21: "glowing production", "frosted reverb tails", "candlelit street ambience")."""
THEME_EXCLUDES: Final = ("loud brass", "cheesy pop")
"""Exclude items a winter, Christmas or year-end theme adds after the vocal (and drum)
items, keeping warm holiday chords while blocking loud brass bands and cheesy pop."""
_WINTER_THEME: Final = re.compile(
    r"christmas|xmas|holiday|festive|winter|snow|year[\s-]?end|new\s+year", re.IGNORECASE)


def seasonal_sounds(theme: str) -> tuple[str, ...]:
    """The seasonal sounds the owner's ``theme`` allows (none for no theme or another)."""
    return SEASONAL_SOUNDS if theme and _WINTER_THEME.search(theme) else ()


WINTER_SCENE: Final = (
    "Warm Christmas holiday atmosphere: a prominently lit decorated Christmas tree with "
    "golden ornaments and warm glowing string lights, festive garland filling the room "
    "with rich amber warmth, soft snow gently falling outside, bright, cozy and "
    "uncluttered.")
"""What a winter, Christmas or year-end theme adds to a template picture prompt (owner
2026-12-21: unmistakably warm Christmasy, never cold or dark)."""
_CHRISTMAS_CUE: Final = re.compile(
    r"\b(?:christmas|ornaments?|garland|fireplace|hearth|string lights|fairy lights|"
    r"festive|holiday|decorated tree|wreath|pine tree|fir tree)\b", re.IGNORECASE)
_WARM_LIGHT: Final = re.compile(
    r"\b(?:warm\w*|gold\w*|amber|cozy|fire\w*|hearth|glow\w*|twinkl\w*|candle\w*)\b",
    re.IGNORECASE)


def theme_scene(theme: str) -> str:
    """The sentence a theme adds to a template picture prompt ("" for no theme)."""
    if not theme:
        return ""
    if seasonal_sounds(theme):
        return WINTER_SCENE
    return f"Seasonal theme: {theme}, shown through the setting and the light."


def theme_problem(scene: str, theme: str) -> str | None:
    """Why Claude's scene does not show a warm winter, Christmas or year-end theme, or
    ``None`` (owner 2026-12-21: unmistakable warm Christmasy, not cold or dark)."""
    if not seasonal_sounds(theme):
        return None
    if not _CHRISTMAS_CUE.search(scene):
        return ("does not show the theme (needs a lit Christmas tree, string lights, "
                "garland, ornaments, or fireplace)")
    if not _WARM_LIGHT.search(scene):
        return "reads cold or dark (needs warm, golden, amber, or cozy holiday lighting)"
    return None


PHRASES_MAX: Final = 18
"""Comma-separated phrases a text may have: the tool follows a short text better than a
long one (owner 2026-12-14, after reading Suno's guides)."""
EXCLUDE_MAX: Final = 6
"""Items of an Exclude text that are kept (the same reason)."""
VOCAL_EXCLUDES: Final = ("vocals", "singing", "choir")
"""What every instrumental's Exclude text starts with (P4's ``suno_exclude`` too)."""
DRUM_EXCLUDES: Final = ("drums", "percussion")
"""What a song without drums keeps next in its Exclude text."""


def exclude_text(text: str, template: str | None,
                 extra: Sequence[str] = ()) -> str | None:
    """Claude's Exclude text as kept (outside review 2026-12-18): it starts with
    :data:`VOCAL_EXCLUDES`, then :data:`DRUM_EXCLUDES` when the template excludes drums
    (a song without drums), then ``extra`` (:data:`THEME_EXCLUDES`), then Claude's other
    items; at most :data:`EXCLUDE_MAX`."""
    items = [item.strip() for item in text.split(",") if item.strip()]
    drumless = "drums" in {item.strip().lower() for item in (template or "").split(",")}
    head = [*VOCAL_EXCLUDES, *(DRUM_EXCLUDES if drumless else ()), *extra]
    kept = list(dict.fromkeys([*head, *(i for i in items if i.lower() not in head)]))
    return ", ".join(kept[:EXCLUDE_MAX]) or None
_FOREGROUND_OPENING: Final = re.compile(
    r"\b(?:lead|solo|melod\w*|arpeggi\w*|riff|hook|theme|tune)\b", re.IGNORECASE)
"""Words that put a melody in front when they are in the text's first phrase."""
_FOREGROUND: Final = re.compile(
    r"\b(?:melody|lead)[-\s]first\b|\bcatchy\b|\bsoaring\b|\bfront\s+and\s+cent(?:er|re)\b"
    r"|\bprominent\s+(?:lead|melody)\b|\bhook[-\s]driven\b|\bsing-?along\b"
    r"|\bcall[-\s]and[-\s]response\b|\banswering\s+melod\w*", re.IGNORECASE)
_FOREGROUND_NEGATED: Final = re.compile(
    r"\b(?:no|not|never|without|avoid(?:ing)?)\s+(?:a\s+)?(?:[a-z-]+\s+)?"
    r"(?:catchy|soaring|prominent|hook[-\s]driven|sing-?along)\b(?:\s+(?:lead|melody|hook))?",
    re.IGNORECASE)


def normal_key(text: str | None) -> str | None:
    """``"D_minor"``, ``"d minor"``... as ``"D minor"``; ``None`` when no key is named."""
    found = _KEY.search((text or "").replace("_", " "))
    if found is None:
        return None
    note, accidental, mode = found.groups()
    sign = "#" if accidental and ("#" in accidental or "♯" in accidental or "sharp" in accidental) \
        else "b" if accidental else ""
    return f"{note}{sign} {'major' if mode.lower().startswith('maj') else 'minor'}"


def _artist_problem(text: str) -> str | None:
    if any(pattern.search(text) for pattern in _ARTIST):
        return "names an artist or a style of someone (\"in the style of\", \"like ...\")"
    try:
        from ..protected_artists import load_protected_artist_policy

        screening = load_protected_artist_policy().screen(text)
    except Exception:  # noqa: BLE001 - the patterns above still apply
        return None
    return "names a protected artist" if screening.blocked else None


def styles_problem(text: str, facts: Facts, *, box: str = "Styles",
                   templates: Sequence[str] = (), seasonal: Sequence[str] = (),
                   drumless: bool = False,
                   require_bell: bool | None = None) -> str | None:
    """Why Claude's Styles (or Prompt) text cannot be used, or ``None``. ``box``: the
    song's box (``Styles`` for Suno, ``Prompt`` for Flow Music); ``templates``: this
    video's template texts, whose instruments (plus :data:`LANE_INSTRUMENTS`) are the
    only ones a text may name; ``seasonal``: the owner's theme's sounds
    (:func:`seasonal_sounds`); ``drumless``: the song excludes drums and percussion;
    ``require_bell``: ``False`` for a warm-harmony relief slot (no bells), ``True`` or
    ``None`` for 1 to 2 bell sounds when ``seasonal`` is active."""
    if len(text) > TEXT_LIMIT:
        return f"is more than {TEXT_LIMIT} characters ({len(text)})"
    if not text.strip():
        return "is empty"
    if not _INSTRUMENTAL.search(text):
        return "does not say instrumental"
    if box == "Styles":  # Suno v6 (outside review 2026-12-18)
        if len(text) > STYLES_MAX:
            return f"is more than {STYLES_MAX} characters ({len(text)})"
        absence = _ABSENCE.search(text)
        if absence:
            return f"names {absence.group(0)!r} (Suno adds what Styles names; use Exclude)"
        if not _ENDS_INSTRUMENTAL.search(text):
            return "does not end with instrumental"
    if templates:
        allowed_instruments = (set().union(*(instruments_named(t) for t in templates))
                               | set(LANE_INSTRUMENTS))
        added = instruments_named(text) - allowed_instruments
        foreign = sorted(added - set(seasonal))
        if foreign:
            return (f"names {foreign[0]!r}, an instrument none of this video's songs has "
                    "(stay with the sub-style's instruments)")
    if seasonal:
        if not _WINTER_THEME.search(text[:120]):
            return ("does not open with the theme (put Christmas/holiday/winter in the "
                    "first 120 characters so the theme is the base ingredient)")
        sounds = [m.group(0).lower() for m in _SEASONAL_SOUND.finditer(text)]
        if require_bell is False:
            if sounds:
                return (f"names {sounds[0]!r} on a warm-harmony slot (leave bells out here "
                        "and carry the theme with warm holiday chords, piano, rhodes, "
                        "strings or harp)")
        else:
            if not sounds:  # owner 2026-12-21: bell slots carry 1 or 2 bell sounds
                return ("has no soft seasonal sound (the theme asks for 1 or 2 bell sounds "
                        "in this song: celesta, glockenspiel, music box or sleigh bells)")
            if len(sounds) > 2:
                return f"has {len(sounds)} bell sounds ({', '.join(sounds)}): keep at most 2"
            bell = _PERCUSSIVE_BELL.search(text) if drumless else None
            if bell:
                return (f"names {bell.group(0)!r} in a song without drums: Suno hears it as "
                        "percussion (use celesta or glockenspiel)")
            if _MUSIC_BOX.search(text) and "major" in (facts.key or "").lower():
                return ("names a music box in a major key: it drifts into a lullaby (use "
                        "celesta or glockenspiel)")
    if _CHOPS.search(text):
        return ("names synth chops: Suno turns them into vocal snippets (use soft muted "
                "plucks or filtered stabs)")
    allowed_light = {m.group(0).lower() for t in templates for m in _VISUAL_WORD.finditer(t)}
    light = [m.group(0) for m in _VISUAL_WORD.finditer(text)
             if m.group(0).lower() not in allowed_light]
    if light:
        return f"names a light or picture word ({light[0]!r}): Suno answers to sound words"
    vocal = _VOCAL_WORD.search(_VOCAL_NEGATED.sub(" ", text))
    if vocal:
        return f"names a vocal part ({vocal.group(0)!r})"
    allowed = {*MOODS, *(m.lower() for m in facts.moods)}
    named = [m.group(1) for m in _MOOD_BEFORE.finditer(text)]
    for listed in _MOOD_LIST.finditer(text):
        named += re.split(r"\s*(?:/|&|\band\b)\s*", listed.group(1).strip())
    off = [m for m in named if m and m.lower() not in allowed | _NOT_A_MOOD]
    # A template phrase kept word for word is P3's own sound, not a mood Claude added:
    # P3's future garage has "dark spacious production", and the prompt tells Claude to
    # keep the template's descriptors (2026-12-21: 6 of #24's songs were refused for it).
    checked = text.lower()
    for template in templates:  # "dark spacious ..." reworded keeps the template's pair
        for pair in re.finditer(rf"\b(?:{'|'.join(_OFF_MOODS)})\s+[a-z-]+", template.lower()):
            checked = checked.replace(pair.group(0), " ")
    off_word = _OFF_MOOD.search(_NEGATED_WORD.sub(" ", checked))
    if off or off_word:
        return (f"names a mood outside {', '.join(sorted(allowed))} "
                f"({(off or [off_word.group(0) if off_word else ''])[0]!r})")
    for found in _BPM.finditer(text):
        if facts.bpm is None or int(found.group(1)) != facts.bpm:
            return f"changes the tempo to {found.group(1)} BPM (the spec says {facts.bpm})"
    for found in _KEY.finditer(text.replace("_", " ")):
        named_key = normal_key(found.group(0))
        if named_key != facts.key:
            return f"names the key {named_key} (the spec says {facts.key or 'no key'})"
    if facts.seconds is not None:
        for found in _SECONDS.finditer(text):
            if int(found.group(1)) != facts.seconds:
                return f"changes the length to {found.group(1)} seconds ({facts.seconds})"
        for found in _MINUTES.finditer(text):
            if abs(float(found.group(1)) * 60 - facts.seconds) > 30:
                return f"changes the length to {found.group(0)} ({facts.seconds} seconds)"
    if _URL.search(text):
        return "contains a URL"
    artist = _artist_problem(text)
    if artist:
        return artist
    foreground = _foreground_problem(text)
    if foreground:
        return foreground
    phrases = len([part for part in text.split(",") if part.strip()])
    return f"has {phrases} phrases (at most {PHRASES_MAX})" if phrases > PHRASES_MAX else None


def _foreground_problem(text: str) -> str | None:
    """Why the text would make a song rather than focus music (owner 2026-12-04)."""
    opening = _FOREGROUND_OPENING.search(text.split(",", 1)[0])
    if opening:
        return f"opens with a melody in front ({opening.group(0)!r} in the first phrase)"
    foreground = _FOREGROUND.search(_FOREGROUND_NEGATED.sub(" ", text))
    if foreground:
        return f"asks for a melody in front ({foreground.group(0)!r})"
    return None


def exclude_problem(text: str) -> str | None:
    """Why Claude's Exclude styles text cannot be used (it may name vocals: excluding
    them is the point), or ``None``."""
    if len(text) > TEXT_LIMIT:
        return f"Exclude is more than {TEXT_LIMIT} characters"
    if _INSTRUMENTAL.search(text):
        return "Exclude names the instrumental itself"
    if _URL.search(text):
        return "Exclude contains a URL"
    problem = _artist_problem(text)
    return None if problem is None else f"Exclude {problem}"


LYRICS_LIMIT: Final = 800
"""Characters of a Suno bracket-only Lyrics structure."""
_LYRICS_HEAD: Final = re.compile(r"\ALyrics(?:\s*\([^)]*\))?:\Z")
_BRACKET_LINE: Final = re.compile(r"\A\[[^\[\]]+\]\Z")
_SECTION_NAME: Final = re.compile(r"\A\[\s*([A-Za-z][A-Za-z0-9 -]{1,24}?)(?:\s*[:\]]|\Z)")
_DRUM_WORDS: Final = re.compile(
    r"\b(?:drums?|percussion|kick|snare|hi-?hats?|shaker|clap|rimshot|808|"
    r"sleigh[\s-]?bells?|jingle\w*|chimes?)\b", re.IGNORECASE)


def lyrics_problem(text: str, *, drumless: bool = False) -> str | None:
    """Why a Suno bracket-only Lyrics structure cannot be used, or ``None``.

    Every non-empty line must be a single ``[...]`` cue (zero sung/spoken lyrics), with
    4 to 8 lines and at least 3 distinct section names so 2:30 clips evolve instead of
    looping.
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return "Lyrics structure is empty"
    if len(text) > LYRICS_LIMIT:
        return f"Lyrics structure is more than {LYRICS_LIMIT} characters ({len(text)})"
    if len(lines) < 4:
        return f"Lyrics structure has only {len(lines)} line(s) (need 4 to 8)"
    if len(lines) > 8:
        return f"Lyrics structure has {len(lines)} lines (at most 8)"
    for line in lines:
        if not _BRACKET_LINE.match(line):
            return f"Lyrics line is not bracket-only ({line[:60]!r})"
    sections: set[str] = set()
    for line in lines:
        m = _SECTION_NAME.match(line)
        if m:
            sections.add(" ".join(m.group(1).lower().split()))
    if len(sections) < 3:
        return (f"Lyrics structure has only {len(sections)} distinct section name(s) "
                "(need at least 3, e.g. Intro, Verse, Chorus, Bridge, Outro)")
    vocal = _VOCAL_WORD.search(_VOCAL_NEGATED.sub(" ", text))
    if vocal:
        return f"Lyrics names a vocal part ({vocal.group(0)!r})"
    if _CHOPS.search(text):
        return "Lyrics names synth chops (Suno turns them into vocal snippets)"
    if _URL.search(text):
        return "Lyrics contains a URL"
    artist = _artist_problem(text)
    if artist:
        return f"Lyrics {artist}"
    if drumless:
        drum = _DRUM_WORDS.search(text)
        if drum:
            return f"Lyrics names {drum.group(0)!r} in a song without drums"
    return None


# -- playlist-level variety blueprint & gate -------------------------------------------------

_PLAYLIST_LANES: Final[tuple[dict[str, Any], ...]] = (
    {
        "lane": "future_garage_chill",
        "opening": "deep future garage",
        "rhythm": "shuffled 2-step or soft garage drums",
        "bass": "deep sine sub bass",
        "space": "wide warm hall reverb",
        "hero_instruments": ("warm synth keys", "soft analog pad", "muted synth pluck"),
    },
    {
        "lane": "analog_synthwave_chill",
        "opening": "downtempo analog synthwave",
        "rhythm": "crisp vintage drum machine, steady laid-back pulse",
        "bass": "warm analog synth bass",
        "space": "warm analog tape saturation",
        "hero_instruments": ("analog poly synth", "chorused electric guitar", "fm electric piano"),
    },
    {
        "lane": "ambient_space_synth",
        "opening": "ambient space electronica",
        "rhythm": "ultra-sparse soft pulse",
        "bass": "slow warm sub drone",
        "space": "vast airy shimmer reverb",
        "hero_instruments": ("glassy synth arp", "harp", "soft string pad"),
        "drumless_ok": True,
    },
    {
        "lane": "minimal_dub_pulse",
        "opening": "minimal dub electronica",
        "rhythm": "tight muted kick and crisp micro-percussion",
        "bass": "round filtered dub bass",
        "space": "dry close-mic studio with subtle dub echo",
        "hero_instruments": ("filtered dub chords", "muted synth stabs", "soft synth keys"),
    },
    {
        "lane": "electronic_jazz_chill",
        "opening": "warm electronic jazz chill",
        "rhythm": "soft brushed kit or lazy breakbeat",
        "bass": "warm fretless or upright-style bass",
        "space": "intimate warm studio room",
        "hero_instruments": ("rhodes", "felt piano", "vibraphone"),
        "drumless_ok": True,
    },
)

def _lane(
    lane: str,
    opening: str,
    rhythm: str,
    bass: str,
    space: str,
    hero: tuple[str, ...],
    *,
    drumless_ok: bool = False,
) -> dict[str, Any]:
    return {
        "lane": lane,
        "opening": opening,
        "rhythm": rhythm,
        "bass": bass,
        "space": space,
        "hero_instruments": hero,
        "drumless_ok": drumless_ok,
    }


_SUBSTYLE_LANES: Final[dict[str, tuple[dict[str, Any], ...]]] = {
    "future_garage_focus": (
        _lane("deep_future_garage", "deep future garage",
              "shuffled 2-step soft garage drums", "deep sine sub bass",
              "wide warm hall reverb", ("warm synth keys", "airy synth pad", "muted synth pluck")),
        _lane("minimal_future_garage", "minimal future garage",
              "sparse garage percussion, muted pulse", "filtered sub bass",
              "dry close-mic studio with subtle dub echo",
              ("filtered synth stabs", "muted synth pluck", "filtered pad")),
        _lane("ambient_future_garage", "ambient future garage",
              "ultra-sparse swung pulse", "slow warm sub drone",
              "vast airy shimmer reverb", ("soft string pad", "harp", "granular pad"),
              drumless_ok=True),
        _lane("dub_future_garage", "dub future garage",
              "soft two-step drums, half-time feel", "round sub bass",
              "warm analog tape saturation",
              ("tape delay wash", "filtered dub chords", "echo electric guitar"),
              drumless_ok=True),
        _lane("soulful_future_garage", "warm soulful future garage",
              "swung soft garage drums", "soft round sub bass",
              "intimate warm studio room", ("rhodes", "felt piano", "vibraphone"),
              drumless_ok=True),
    ),
    "downtempo_synth": (
        _lane("downtempo_analog_synth", "downtempo analog synth",
              "downtempo electronic drums, steady pulse", "warm analog synth bass",
              "warm analog tape saturation", ("analog poly synth", "soft analog pad")),
        _lane("ambient_downtempo_synth", "ambient downtempo synth",
              "ultra-sparse soft beat", "slow warm sub drone",
              "vast airy shimmer reverb", ("string pad", "granular pad", "harp"),
              drumless_ok=True),
        _lane("dub_downtempo_synth", "dub downtempo synth",
              "muted soft electronic drums", "round synth bass",
              "dry close-mic studio with subtle dub echo",
              ("filtered synth chords", "muted synth pluck", "chorus pad")),
        _lane("warm_synth_lounge", "warm synth lounge",
              "brushed drums, lazy groove", "fretless electric bass",
              "intimate warm studio room", ("rhodes", "felt piano", "vibraphone"),
              drumless_ok=True),
        _lane("chillwave_downtempo_synth", "chillwave downtempo synth",
              "soft electronic drums, laid-back pulse", "warm sub bass",
              "wide warm hall reverb",
              ("chorused electric guitar", "fm electric piano", "slow sweep pad"),
              drumless_ok=True),
    ),
    "ambient_breakbeat": (
        _lane("ambient_breakbeat_core", "ambient breakbeat",
              "soft breakbeat drums, flowing groove", "soft round sub bass",
              "wide warm hall reverb", ("ambient synth pad", "echo electric guitar")),
        _lane("brushed_breakbeat_chill", "brushed breakbeat chill",
              "brushed breakbeat drums", "muted electric bass",
              "intimate warm studio room", ("felt piano", "soft rhodes", "vibraphone"),
              drumless_ok=True),
        _lane("dub_ambient_breakbeat", "dub ambient breakbeat",
              "filtered breakbeat drums", "round synth bass",
              "dry close-mic studio with subtle dub echo",
              ("muted synth pluck", "granular pad", "tape delay wash")),
        _lane("analog_tape_breakbeat", "analog tape breakbeat",
              "lazy soft breaks", "warm sub bass",
              "warm analog tape saturation",
              ("soft analog lead", "slow chorus pad", "guitar harmonics"),
              drumless_ok=True),
        _lane("ambient_breakbeat_drift", "ambient breakbeat drift",
              "ultra-sparse soft breakbeat", "slow warm sub drone",
              "vast airy shimmer reverb",
              ("shimmer pad", "soft string pad", "harp"), drumless_ok=True),
    ),
    "minimal_pulse": (
        _lane("minimal_dub_electronica", "minimal dub electronica",
              "muted kick pulse, crisp micro-percussion", "filtered sub bass",
              "dry close-mic studio with subtle dub echo",
              ("dub chord echo", "filtered pad", "muted synth pluck")),
        _lane("minimal_pulse_electronica", "minimal pulse electronica",
              "soft clicks and kick, hypnotic pulse", "round synth bass",
              "clean dry studio space",
              ("sequenced synth pluck", "sine pluck", "soft analog pad")),
        _lane("warm_minimal_electronica", "warm minimal electronica",
              "soft rimshot pulse", "warm sub bass",
              "warm analog tape saturation", ("felt piano", "rhodes", "soft analog pad"),
              drumless_ok=True),
        _lane("minimal_mallet_electronica", "minimal mallet electronica",
              "soft shaker percussion", "soft sine bass",
              "intimate warm studio room",
              ("vibraphone", "soft synth keys", "thin string pad"), drumless_ok=True),
        _lane("minimal_ambient_electronica", "minimal ambient electronica",
              "minimal electronic drums", "slow warm sub drone",
              "vast airy shimmer reverb",
              ("granular pad", "harp", "digital pad"), drumless_ok=True),
    ),
    "deep_work_chillstep": (
        _lane("deep_chillstep", "deep chillstep",
              "half-time soft drums", "smooth sub bass",
              "wide warm hall reverb", ("lush synth pad", "soft pluck synth")),
        _lane("brushed_chillstep", "brushed chillstep",
              "half-time brushed drums", "warm sub bass",
              "intimate warm studio room", ("felt piano", "rhodes", "vibraphone"),
              drumless_ok=True),
        _lane("ambient_chillstep", "ambient chillstep",
              "sparse half-time kit", "deep sine bass",
              "vast airy shimmer reverb", ("shimmer pad", "soft string pad", "harp"),
              drumless_ok=True),
        _lane("dub_chillstep", "dub chillstep",
              "minimal electronic drums, spacious gaps", "round synth bass",
              "dry close-mic studio with subtle dub echo",
              ("filtered pad", "muted synth stabs", "glass pad")),
        _lane("analog_chillstep", "analog chillstep",
              "soft half-time electronic pulse", "warm sub bass",
              "warm analog tape saturation",
              ("ambient electric guitar swells", "granular pad", "warm glass keys"),
              drumless_ok=True),
    ),
    "restrained_retro_future": (
        _lane("downtempo_analog_retro", "downtempo analog retro synth",
              "soft gated drums, steady pulse", "soft analog bass",
              "warm analog tape saturation", ("analog poly synth", "chorus pad")),
        _lane("retro_electric_piano", "retro electric piano synth",
              "soft electronic drums", "round synth bass",
              "intimate warm studio room", ("rhodes", "fm electric piano", "felt piano"),
              drumless_ok=True),
        _lane("arpeggiated_retro", "arpeggiated retro electronica",
              "soft drum machine, crisp pulse", "soft synth bass",
              "wide warm hall reverb",
              ("warm analog arpeggio", "arpeggiated pluck synth", "lush string pad")),
        _lane("ambient_retro_synth", "ambient retro synth",
              "ultra-sparse retro pulse", "slow warm sub drone",
              "vast airy shimmer reverb",
              ("vintage string pad", "slow filter sweep pad", "harp"),
              drumless_ok=True),
        _lane("dub_retro_electronica", "dub retro electronica",
              "muted retro drum machine", "warm sub bass",
              "dry close-mic studio with subtle dub echo",
              ("chorused electric guitar", "soft analog pad", "muted synth stabs"),
              drumless_ok=True),
    ),
    "organic_electronic": (
        _lane("organic_downtempo", "organic downtempo electronica",
              "hand percussion, natural groove", "warm sub bass",
              "intimate warm studio room", ("soft analog pad", "wooden mallet synth")),
        _lane("acoustic_organic", "acoustic organic electronica",
              "soft frame drum kit", "upright bass",
              "warm natural room acoustics",
              ("acoustic guitar harmonics", "felt piano", "harp"), drumless_ok=True),
        _lane("ambient_organic", "ambient organic electronica",
              "ultra-sparse brushed wood percussion", "soft acoustic bass",
              "vast airy shimmer reverb", ("airy synth pad", "soft string pad", "vibraphone"),
              drumless_ok=True),
        _lane("organic_ambient_chill", "organic ambient chill",
              "minimal natural pulse", "round synth bass",
              "warm analog tape saturation",
              ("granular pad", "rhodes", "warm reed pad"), drumless_ok=True),
        _lane("organic_dub_electronica", "organic dub electronica",
              "shaker and rim percussion", "warm sub bass",
              "dry close-mic studio with subtle dub echo",
              ("glass pad", "muted synth pluck", "acoustic guitar"), drumless_ok=True),
    ),
    "soft_cyber_electronica": (
        _lane("soft_glitch_electronica", "soft glitch electronica",
              "soft glitch percussion", "filtered sub bass",
              "dry close-mic studio with subtle dub echo",
              ("digital pad", "muted synth pluck")),
        _lane("minimal_cyber_electronica", "minimal cyber electronica",
              "clicky micro-beats", "soft fm bass",
              "clean dry studio space",
              ("crystal pluck synth", "glass mallet synth", "soft noise bed")),
        _lane("cyber_electric_piano", "cyber electric piano chill",
              "minimal electronic drums", "round synth bass",
              "intimate warm studio room", ("rhodes", "fm electric piano", "felt piano"),
              drumless_ok=True),
        _lane("ambient_cyber_electronica", "ambient cyber electronica",
              "ultra-sparse digital pulse", "slow warm sub drone",
              "vast airy shimmer reverb", ("shimmer pad", "glass pad", "harp"),
              drumless_ok=True),
        _lane("warm_cyber_electronica", "warm cyber electronica",
              "soft electronic drums", "warm sub bass",
              "warm analog tape saturation",
              ("granular pad", "vibraphone", "data stream pad"), drumless_ok=True),
    ),
    "piano_synth_concentration": (
        _lane("ambient_piano_electronica", "ambient piano electronica",
              "minimal electronic drums", "warm sub bass",
              "wide warm hall reverb", ("felt piano", "soft synth pad")),
        _lane("solo_ambient_piano", "solo ambient piano synth",
              "ultra-sparse quiet pulse", "soft cello drone",
              "intimate close studio room", ("upright piano", "felt piano resonance"),
              drumless_ok=True),
        _lane("brushed_piano_electronica", "brushed piano electronica",
              "soft brushed kit", "bowed double bass",
              "warm analog tape saturation",
              ("soft grand piano", "rhodes", "vibraphone"), drumless_ok=True),
        _lane("delayed_piano_electronica", "delayed piano electronica",
              "gentle kick pulse", "soft synth bass",
              "dry close-mic studio with subtle dub echo",
              ("felt piano with delay", "granular pad", "muted synth pluck")),
        _lane("cinematic_piano_electronica", "cinematic piano electronica",
              "ultra-sparse soft pulse", "slow warm sub drone",
              "vast airy shimmer reverb",
              ("slow string swells", "shimmer pad", "harp"), drumless_ok=True),
    ),
}

_SUBSTYLE_ALIASES: Final[dict[str, str]] = {
    "future garage": "future_garage_focus",
    "soft cyber electronica": "soft_cyber_electronica",
    "minimal pulse": "minimal_pulse",
    "ambient breakbeat": "ambient_breakbeat",
    "downtempo synth": "downtempo_synth",
    "deep-work chillstep": "deep_work_chillstep",
    "deep work chillstep": "deep_work_chillstep",
    "restrained retro-future": "restrained_retro_future",
    "restrained retro future": "restrained_retro_future",
    "organic electronic": "organic_electronic",
    "piano & synth concentration": "piano_synth_concentration",
    "piano synth concentration": "piano_synth_concentration",
}


def _resolve_substyle(subgenre: str | None) -> str | None:
    if not subgenre:
        return None
    norm = " ".join(str(subgenre).strip().lower().split())
    if norm in _SUBSTYLE_LANES:
        return norm
    underscored = norm.replace(" ", "_").replace("-", "_")
    if underscored in _SUBSTYLE_LANES:
        return underscored
    return _SUBSTYLE_ALIASES.get(norm)

_LYRICS_ARCS: Final[tuple[tuple[str, str], ...]] = (
    ("slow_build_swell", "[Intro] -> [Build] -> [Warm Swell] -> [Break] -> [Outro]"),
    ("groove_breakdown_return", "[Intro] -> [Groove A] -> [Breakdown] -> [Groove B] -> [Outro]"),
    ("solo_to_full_to_solo", "[Solo Intro] -> [Verse] -> [Chorus] -> [Bridge] -> [Solo Outro]"),
    ("classic_ab_lift", "[Intro] -> [Verse] -> [Chorus] -> [Bridge] -> [Verse] -> [Outro]"),
    ("two_movement_drift",
     "[Opening Movement] -> [Development] -> [Harmonic Shift] -> [Second Movement] -> [Fade Out]"),
)

_EXEMPT_REPEAT_TAGS: Final = frozenset({"instrumental", *MOODS})


def _bell_options(song: Song) -> tuple[str, ...]:
    drumless = "percussion" in str(song.exclude or "").lower()
    major = "major" in (song.facts.key or "").lower()
    opts = ["celesta", "glockenspiel"]
    if not drumless:
        opts.append("sleigh bells")
    if not major:
        opts.append("music box")
    return tuple(opts)


def playlist_blueprint(
    songs: Sequence[Song],
    *,
    theme: str = "",
    subgenre: str | None = None,
) -> list[dict[str, Any]]:
    """Deterministically assign each song a contrasting sonic lane (scoped to the video's
    ``subgenre`` so videos stay distinct), space, lyrics arc, and (under a
    winter/Christmas theme) bell vs. warm-harmony role."""
    resolved = _resolve_substyle(subgenre)
    lanes = _SUBSTYLE_LANES.get(resolved, _PLAYLIST_LANES) if resolved else _PLAYLIST_LANES
    drumless_pref = tuple(i for i, ln in enumerate(lanes) if ln.get("drumless_ok")) or tuple(
        range(len(lanes))
    )
    themed = bool(seasonal_sounds(theme))
    has_bell_tpl = [bool(_SEASONAL_SOUND.search(_without_chops(s.text))) for s in songs]
    # ~35% warm-harmony (no bells) for ear relief when batch has >=3 songs.
    warm_slots: set[int] = set()
    if themed and len(songs) >= 3:
        target = max(1, round(len(songs) * 0.35))
        candidates = [i for i in range(len(songs)) if i % 3 == 2 and not has_bell_tpl[i]]
        if len(candidates) < target:
            candidates += [i for i in range(len(songs))
                           if i not in candidates and not has_bell_tpl[i]]
        warm_slots = set(candidates[:target])

    out: list[dict[str, Any]] = []
    prev_lane = -1
    prev_arc = -1
    bell_idx = 0
    for idx, song in enumerate(songs):
        drumless = "percussion" in str(song.exclude or "").lower()
        if drumless:
            lane_idx = next(
                (p for p in drumless_pref if p != prev_lane),
                drumless_pref[idx % len(drumless_pref)],
            )
        else:
            lane_idx = idx % len(lanes)
            if lane_idx == prev_lane:
                lane_idx = (lane_idx + 1) % len(lanes)
        prev_lane = lane_idx
        lane = lanes[lane_idx]

        arc_idx = (idx + idx // len(_LYRICS_ARCS)) % len(_LYRICS_ARCS)
        if arc_idx == prev_arc:
            arc_idx = (arc_idx + 1) % len(_LYRICS_ARCS)
        prev_arc = arc_idx
        arc_name, arc_template = _LYRICS_ARCS[arc_idx]

        opening = str(lane["opening"])
        if themed and not _WINTER_THEME.search(opening):
            opening = f"christmas {opening}"

        bp: dict[str, Any] = {
            "slot": idx + 1,
            "lane": lane["lane"],
            "opening_style": opening,
            "rhythm": ("free-time (no drums, no percussion, no sleigh bells)"
                       if drumless else lane["rhythm"]),
            "bass": lane["bass"],
            "space": lane["space"],
            "hero_instruments": list(lane["hero_instruments"]),
            "lyrics_arc": f"{arc_name}: {arc_template}",
            "drumless": drumless,
        }
        if themed:
            if idx in warm_slots:
                bp["bell_role"] = "warm_harmony"
                bp["bell_note"] = ("NO bells in this song: carry Christmas via warm holiday "
                                   "jazz-synth chords, felt piano/rhodes, soft strings or harp.")
            else:
                opts = _bell_options(song)
                chosen = opts[bell_idx % len(opts)]
                bell_idx += 1
                bp["bell_role"] = "bell"
                bp["suggested_bell"] = chosen
        out.append(bp)
    return out


def _lyrics_arc_key(lyrics: str | None) -> str:
    if not lyrics:
        return ""
    names = []
    for raw in lyrics.splitlines():
        m = _SECTION_NAME.match(raw.strip())
        if m:
            names.append(" ".join(m.group(1).lower().split()))
    return "|".join(names)


def album_variety_problems(
    items: Sequence[tuple[str, str, str | None]],
) -> dict[str, str]:
    """Flag excess repetition across an ordered batch of ``(stem, styles, lyrics)``.

    Leaves batches smaller than 4 untouched. Walks in playlist order and flags only the
    offending excess songs so earlier valid songs remain intact.
    """
    n = len(items)
    if n < 4:
        return {}
    max_opening = max(2, n // 4)
    max_tag = max(2, (n * 3) // 10)
    max_arc = max(2, (n * 2) // 5)
    opening_counts: dict[str, int] = {}
    tag_counts: dict[str, int] = {}
    arc_counts: dict[str, int] = {}
    prev_opening = ""
    flagged: dict[str, str] = {}

    for stem, styles, lyrics in items:
        tags = [" ".join(p.strip().lower().split()) for p in styles.split(",") if p.strip()]
        opening = tags[0] if tags else ""
        if opening and opening == prev_opening:
            flagged[stem] = f"repeats the previous song's opening genre ({opening!r})"
            continue
        if opening and opening_counts.get(opening, 0) >= max_opening:
            flagged[stem] = (f"opening genre {opening!r} repeats too often across the "
                             f"playlist (max {max_opening})")
            continue
        dup_tag = next(
            (t for t in dict.fromkeys(tags[1:])
             if t not in _EXEMPT_REPEAT_TAGS
             and not _BPM.fullmatch(t)
             and not _KEY.fullmatch(t)
             and tag_counts.get(t, 0) >= max_tag),
            None,
        )
        if dup_tag is not None:
            flagged[stem] = (f"phrase {dup_tag!r} repeats too often across the playlist "
                             f"(max {max_tag})")
            continue
        arc = _lyrics_arc_key(lyrics)
        if arc and arc_counts.get(arc, 0) >= max_arc:
            flagged[stem] = (f"Lyrics section structure ({arc.replace('|', ' -> ')}) "
                             f"repeats too often across the playlist (max {max_arc})")
            continue
        if opening:
            opening_counts[opening] = opening_counts.get(opening, 0) + 1
            prev_opening = opening
        for t in dict.fromkeys(tags[1:]):
            if (t not in _EXEMPT_REPEAT_TAGS
                    and not _BPM.fullmatch(t)
                    and not _KEY.fullmatch(t)):
                tag_counts[t] = tag_counts.get(t, 0) + 1
        if arc:
            arc_counts[arc] = arc_counts.get(arc, 0) + 1
    return flagged


# -- P4's sheets and records -----------------------------------------------------------------

_HEAD: Final = re.compile(r"\A(Styles|Prompt) \((\d+) characters;([^)]*)\):\Z")
_EXCLUDE: Final = "Exclude styles: "
_SAVE_AS: Final = re.compile(r"^Save as: ([A-Za-z0-9_-]+)\.wav$", re.MULTILINE)
_LENGTH: Final = re.compile(r"^Length: about (\d+) seconds", re.MULTILINE)


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)  # P4's file-name rule


@dataclass(frozen=True, slots=True)
class Song:
    """One song still to be made, as P4 asked for it."""

    stem: str
    code: str
    sheet: Path
    record: Path
    field: str
    """``Styles`` (Suno) or ``Prompt`` (Flow Music): the box the text is pasted into."""
    text: str
    exclude: str | None
    lines: tuple[str, ...]
    facts: Facts
    lyrics: str | None = None
    """Tailored bracket-only Lyrics structure (Suno only)."""


@dataclass(frozen=True, slots=True)
class Brief:
    """What one request about one video tells Claude."""

    direction: dict[str, Any]
    songs: list[Song]
    recent: list[dict[str, Any]]
    context: dict[str, Any] = field(default_factory=dict)
    """Variety plan §2.2: ``video_brief`` (the brief the run started from),
    ``sound_findings`` (plain sentences on how the last videos sounded),
    ``owner_notes`` and ``rules_of_thumb`` (the owner's listening labels); each optional."""


def _load(path: Path) -> dict[str, Any] | None:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) and isinstance(loaded.get("songs"), dict) else None


def _field(lines: Sequence[str]) -> tuple[str, str, str | None, str | None] | None:
    if len(lines) < 2:
        return None
    head = _HEAD.match(lines[0])
    if head is None:
        return None
    exclude = next((x[len(_EXCLUDE):] for x in lines[2:] if x.startswith(_EXCLUDE)), None)
    lyrics_lines: list[str] = []
    for i in range(2, len(lines)):
        if _LYRICS_HEAD.match(lines[i]):
            for raw in lines[i + 1:]:
                stripped = raw.strip()
                if stripped.startswith("[") and stripped.endswith("]"):
                    lyrics_lines.append(stripped)
                else:
                    break
            break
    lyrics = "\n".join(lyrics_lines) if lyrics_lines else None
    return head.group(1), lines[1], exclude, lyrics


def facts_of(prompt: str, block: str) -> Facts:
    """P3's facts from P4's recorded prompt and the sheet's song entry."""
    bpm = re.search(r"\b(\d{2,3}) BPM\b", prompt)
    key = re.search(r"harmonic key: ([^.]+)", prompt)
    moods = re.search(r"\bmood: ([^.]+)", prompt)
    length = _LENGTH.search(block)
    return Facts(bpm=int(bpm.group(1)) if bpm else None,
                 key=normal_key(key.group(1)) if key else None,
                 moods=tuple(m.strip() for m in moods.group(1).split(",")) if moods else (),
                 seconds=int(length.group(1)) if length else None,
                 instrumental="Instrumental: yes" in block)


def waiting_songs(inboxes: Sequence[Path], tracks: Iterable[str]) -> list[Song]:
    """The instrumental songs of ``tracks`` still to be made whose record was never
    written by the director (a saved song is never rewritten)."""
    songs: list[Song] = []
    for track in tracks:
        for inbox in inboxes:
            sheet, record_path = (inbox / f"{_safe(track)}.prompts.txt",
                                  inbox / f"{_safe(track)}.songs.json")
            record = _load(record_path)
            if record is None or record.get("written_by") or not sheet.is_file():
                continue
            entries = {str(code): e for code, e in record["songs"].items()
                       if isinstance(e, dict) and isinstance(e.get("stem"), str)
                       and isinstance(e.get("lines"), list)}
            for block in sheet.read_text(encoding="utf-8").split("--- Song ")[1:]:
                saved = _SAVE_AS.search(block)
                if saved is None or "Instrumental: yes" not in block:
                    continue
                stem = saved.group(1)
                if (inbox / f"{stem}.wav").is_file():
                    continue
                code = next((c for c, e in entries.items()
                             if stem == e["stem"] or stem.startswith(f"{e['stem']}-r")), None)
                if code is None:
                    continue
                lines = tuple(str(x) for x in entries[code]["lines"])
                found = _field(lines)
                if found is None:
                    continue
                songs.append(Song(stem=stem, code=code, sheet=sheet, record=record_path,
                                  field=found[0], text=found[1], exclude=found[2],
                                  lines=lines,
                                  facts=facts_of(str(entries[code].get("prompt") or ""),
                                                 block),
                                  lyrics=found[3]))
    return songs


def recorded_prompts(inboxes: Sequence[Path], tracks: Iterable[str],
                     limit: int = 8) -> list[str]:
    """The texts an earlier video's songs were made from (its records, in the inbox or
    moved out with a finished plan)."""
    texts: list[str] = []
    for track in tracks:
        name = f"{_safe(track)}.songs.json"
        for inbox in inboxes:
            for path in [inbox / name, *sorted(inbox.glob(f"*/*/{name}"))]:
                record = _load(path)
                for entry in (record or {}).get("songs", {}).values():
                    found = _field([str(x) for x in (entry or {}).get("lines") or []])
                    if found and found[1] not in texts:
                        texts.append(found[1])
                if len(texts) >= limit:
                    return texts[:limit]
    return texts


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.part")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _new_lines(song: Song, text: str, exclude: str | None,
               lyrics: str | None = None) -> list[str]:
    head = _HEAD.match(song.lines[0])
    assert head is not None  # a Song is only made from a line that matches
    out = [f"{song.field} ({len(text)} characters;{head.group(3)}):", text]
    skipping_lyrics = False
    for line in song.lines[2:]:
        if skipping_lyrics:
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                continue
            skipping_lyrics = False
        if _LYRICS_HEAD.match(line):
            skipping_lyrics = True
            continue
        if line.startswith(_EXCLUDE):
            out.append(f"{_EXCLUDE}{exclude or line[len(_EXCLUDE):]}")
        elif not line.startswith("Warning: "):  # P4's cut-off warning: the text fits
            out.append(line)
    if song.field == "Styles" and lyrics:
        out.append("Lyrics (bracket-only structure; paste into Lyrics):")
        out.extend(ln.strip() for ln in lyrics.splitlines() if ln.strip())
    return out


def _store(songs: Sequence[Song], written: Mapping[str, list[str]],
           refused: Mapping[str, str], director: dict[str, Any]) -> None:
    """Write each record once (``written``: stem -> new lines) and re-render its sheet."""
    for record_path in dict.fromkeys(s.record for s in songs):
        mine = [s for s in songs if s.record == record_path]
        record = _load(record_path)
        if record is None:
            continue
        for song in mine:
            entry = record["songs"][song.code]
            if song.stem in written:
                entry.update(template_prompt=song.text, template_lines=list(song.lines),
                             lines=written[song.stem], written_by="claude")
            else:
                entry.update(written_by="template",
                             director_refused=refused.get(song.stem, director.get("reason")))
        record["written_by"] = "claude" if any(s.stem in written for s in mine) else "template"
        record["director"] = director
        _write_atomic(record_path, json.dumps(record, indent=2, sort_keys=True) + "\n")
        sheet = mine[0].sheet
        text = sheet.read_text(encoding="utf-8")
        blocks = text.split("--- Song ")
        for n, block in enumerate(blocks):
            for song in mine:
                if song.stem in written and f"Save as: {song.stem}.wav\n" in block:
                    blocks[n] = block.replace("\n".join(song.lines),
                                              "\n".join(written[song.stem]), 1)
        if "--- Song ".join(blocks) != text:
            _write_atomic(sheet, "--- Song ".join(blocks))


# -- P6's thumbnail jobs ---------------------------------------------------------------------

ART_LIMIT: Final = 1800
"""Characters of one scene."""
PHRASE_LIMIT: Final = 20
"""Characters of a picture's phrase (guide 2026-12-18: big text needs few letters)."""
TEXT_ZONES: Final = ("upper_left", "upper_right", "top")
"""Where the import may draw the phrase (``media_factory.thumbnail_art.guide``)."""
RECENT_ART: Final = 4
_ART_SUFFIXES: Final = (".png", ".jpg", ".jpeg", ".webp")
_PHRASE: Final = re.compile(r"[A-Za-z][A-Za-z '&.!-]*")
_CLAIM: Final = re.compile(
    r"\b(?:hz|hertz|adhd|brain\w*|memor\w*|iq|binaural|heal\w*|cure\w*|sleep\w*|"
    r"meditat\w*|relax\w*|stillness|slow\w*|anxiety|insomnia|dopamine)\b", re.IGNORECASE)
"""Phrase words the guide's text policy rules out (claims; sleep or meditation reads)."""
_BODY: Final = re.compile(r"\b(?:hands?|fingers?|selfies?|portraits?)\b", re.IGNORECASE)
_BODY_NEGATED: Final = re.compile(
    r"\b(?:no|without|never)\s+(?:[a-z-]+\s+){0,2}?(?:hands?|fingers?|selfies?|portraits?)"
    r"(?:\s*(?:,|\bor\b|\band\b)\s*(?:no\s+)?(?:hands?|fingers?|faces?))*\b", re.IGNORECASE)
_QUOTED: Final = re.compile(r"[\"“”]([^\"“”]*)[\"“”]")


@dataclass(frozen=True, slots=True)
class ArtVariant:
    """One of P6's three pictures, as the template wrote it."""

    letter: str
    style_id: str
    label: str
    look: str
    prompt: str
    text: str
    text_zone: str = ""
    """Where the template keeps the scene clean for the phrase ("" for an old job)."""


@dataclass(frozen=True, slots=True)
class ArtBrief:
    folder: Path
    direction: dict[str, Any]
    variants: list[ArtVariant]
    rules: str
    """The guide's rules, sent to Claude as context (never appended to a prompt)."""
    recent: list[dict[str, Any]]


def _letter(variant: Mapping[str, Any]) -> str:
    return str(variant.get("variant_key") or "").removeprefix("art_").upper()


def art_job_open(folder: Path) -> dict[str, Any] | None:
    """The package's job while Claude may still write it: never written by the director
    and no image saved in its folder yet (the owner is not working from it)."""
    try:
        job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
        saved = any(p.is_file() and p.suffix.lower() in _ART_SUFFIXES for p in folder.iterdir())
    except (OSError, ValueError):
        return None
    if (not isinstance(job, dict) or job.get("written_by") or saved
            or not isinstance(job.get("variants"), list)):
        return None
    return job


def recent_art(inbox: Path, exclude: str, limit: int = RECENT_ART) -> list[dict[str, Any]]:
    """The newest other jobs' pictures (style, phrase, prompt), newest first."""
    jobs: list[tuple[float, dict[str, Any]]] = []
    for path in inbox.glob("mpkg_*/job.json"):
        if path.parent.name == exclude:
            continue
        try:
            jobs.append((path.stat().st_mtime, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue
    out = []
    for _, job in sorted(jobs, key=lambda j: j[0], reverse=True)[:limit]:
        out.append({"title": job.get("title"), "pictures": [
            {"style": v.get("style_id"), "phrase": v.get("text"),
             "prompt": str(v.get("prompt") or "")[:700]}
            for v in job.get("variants") or [] if isinstance(v, dict)]})
    return out


def art_problem(scene: str, phrase: str, text_zone: str, *,
                taken: Iterable[str] = ()) -> str | None:
    """Why Claude's picture cannot be used, or ``None``. ``taken``: phrases already used
    (this video's other pictures, the recent videos)."""
    if (not _PHRASE.fullmatch(phrase) or len(phrase.split()) > 3
            or len(phrase) > PHRASE_LIMIT):
        return (f"phrase {phrase!r} is not one to three words of letters (at most "
                f"{PHRASE_LIMIT} characters)")
    if phrase.casefold() in {t.casefold() for t in taken}:
        return f"phrase {phrase!r} repeats a recent picture's phrase"
    if _CLAIM.search(phrase):
        return f"phrase {phrase!r} makes a claim or reads as sleep or meditation"
    if text_zone not in TEXT_ZONES:
        return f"text zone {text_zone!r} is not one of {', '.join(TEXT_ZONES)}"
    if not scene.strip():
        return "the scene is empty"
    if len(scene) > ART_LIMIT:
        return f"the scene is more than {ART_LIMIT} characters"
    if _QUOTED.search(scene) or any(q in scene for q in "\"“”"):
        return "the scene quotes words (the image has no text)"
    body = _BODY.search(_BODY_NEGATED.sub(" ", scene))
    if body:
        return f"the scene shows a person up close ({body.group(0)!r})"
    if _URL.search(scene):
        return "contains a URL"
    genre = _SCENE_GENRE.search(scene)
    if genre:
        return f"the scene names a music genre ({genre.group(0)!r}), which has no picture"
    if _RAIN.search(scene) and _SNOW.search(scene):
        return "the scene has rain and snow together (it renders as slush): choose one"
    return _artist_problem(scene)


_SCENE_GENRE: Final = re.compile(
    r"\b(?:future[\s-]garage|chillstep|breakbeat|electronica|downtempo|synthwave|"
    r"lo-?fi|techno|edm)\b", re.IGNORECASE)
_RAIN: Final = re.compile(r"\b(?:rain\w*|downpour|drizzle)\b", re.IGNORECASE)
_SNOW: Final = re.compile(r"\bsnow\w*\b", re.IGNORECASE)
"""Gemini review 2026-12-21 of project #24's pictures: "future-garage cityscape" has no
picture, and rain with snow renders as slush."""


def _store_art(brief: ArtBrief, written: Mapping[str, tuple[str, str, str]],
               refused: Mapping[str, str], director: dict[str, Any]) -> bool:
    """Write the job once (``written``: letter -> prompt, phrase, text zone) and its
    PROMPTS.md;
    ``False`` when an image was saved or the job written in the meantime."""
    job = art_job_open(brief.folder)
    if job is None:
        return False
    md_path = brief.folder / "PROMPTS.md"
    md = md_path.read_text(encoding="utf-8") if md_path.is_file() else None
    for variant in job["variants"]:
        letter = _letter(variant)
        if letter in written:
            prompt, phrase, zone = written[letter]
            if md is not None:
                md = md.replace(
                    f"## {letter}.png: {variant.get('style_id')} (text: \"{variant.get('text')}\")",
                    f"## {letter}.png: {variant.get('style_id')} (text: \"{phrase}\")", 1)
                md = md.replace(str(variant.get("prompt")), prompt, 1)
            variant.update(template_prompt=variant.get("prompt"),
                           template_text=variant.get("text"), prompt=prompt, text=phrase,
                           text_zone=zone, written_by="claude")
        else:
            variant.update(written_by="template",
                           director_refused=refused.get(letter, director.get("reason")))
            extra = theme_scene(str(brief.direction.get("owner_theme") or ""))
            prompt = str(variant.get("prompt") or "")
            if extra and extra not in prompt:  # the template shows the theme too
                if md is not None:
                    md = md.replace(prompt, f"{prompt} {extra}", 1)
                variant["prompt"] = f"{prompt} {extra}"
    job["written_by"] = "claude" if written else "template"
    job["director"] = director
    _write_atomic(brief.folder / "job.json", json.dumps(job, indent=1, ensure_ascii=False))
    if md is not None:
        _write_atomic(md_path, md)
    return True


# -- the requests ----------------------------------------------------------------------------

SONGS_SYSTEM: Final = (
    "You are the music director of a YouTube channel of instrumental deep-focus "
    "electronic music for work and study. For each song of one video you write the text "
    "the owner pastes into Suno v6's Styles box (or, for an older run, Flow Music's Prompt "
    "box), and you review variety. Keep every fixed fact exactly (tempo in BPM, key, "
    "length, instrumental); moods only from: focused, calm, dreamy, hopeful, uplifting; "
    "no artist names, no \"in the style of\" or \"like <artist>\", no URLs; one line of "
    "comma-separated tags.\n"
    "SUNO STYLES: Suno v6 reads every word of Styles as something to add, weighs the "
    "first tags most and follows a short list best. Write 120 to 250 characters of "
    "positive, concrete musical tags in this order: the template's genre tag (never "
    "\"focus music\", which brings generic muzak), the mood, BPM, key, 3 to 4 specific "
    "instruments with their sonic roles (drums and bass first, then pads, the lead last "
    "and soft), the groove, the production texture, and \"instrumental\" as the very last "
    "tag. Never write \"no vocals\", \"no drums\", \"background listening\", \"nothing "
    "that grabs attention\" or any word for what is absent: it backfires. Focus music "
    "works by hypnotic repetition and tactile muted grooves (a steady muted kick, round "
    "sub bass, filtered dub chords, a quiet repeating ostinato), not by describing "
    "absence. No scene or story words, no mixing words (mix, master, headroom). Never "
    "open with the lead, a melody, an arpeggio or a riff; never ask for a catchy or "
    "prominent melody, a hook or a lift.\n"
    "PLAYLIST VARIETY (CRITICAL): each song in the request carries a \"blueprint\" "
    "(lane, opening_style, rhythm, bass, space, hero_instruments, lyrics_arc, and under "
    "a winter theme bell_role). Follow EACH song's blueprint faithfully so consecutive "
    "tracks sound like distinct songs on a curated label compilation, never 20 clones. "
    "Open Styles with that song's blueprint opening_style (never repeat the previous "
    "song's opening genre; never use the same opening genre on more than 25% of songs). "
    "Use the blueprint's contrasting rhythm, bass, hero_instruments, and space (alternate "
    "dry close-mic, tape saturation, dub echo, and wide hall reverb — never repeat the "
    "same reverb or pad phrase on more than 30% of songs). Use only instruments from "
    "the template texts, the lane instruments (rhodes, piano, vibraphone, harp, guitar, "
    "organ), or the theme's allowed bells (no pan flute, trumpet, saxophone, banjo, etc.).\n"
    "Use sound words only, never light or picture words (glowing, frosted, candlelit, "
    "-lit, amber): Suno does not hear them. Never synth chops of any kind (Suno turns "
    "them into vocal snippets): use soft muted plucks or filtered stabs.\n"
    "OWNER THEME (only when the request gives one): for a winter, Christmas or "
    "year-end theme, Christmas/holiday is the PRIMARY BASE INGREDIENT, cooked in each "
    "song's assigned lane style (not a 1% garnish). Open Styles with the blueprint's "
    "Christmas/holiday opening_style inside the first 120 characters, then an allowed "
    "mood (focused, calm, dreamy, hopeful, uplifting — never dark or nostalgic), BPM, key. "
    "Follow bell_role strictly: if \"bell\", include 1 to 2 festive bell sounds (using "
    "suggested_bell; sleigh bells only on drum tracks, music box only in minor keys — a "
    "template's bell synth counts as 1); if \"warm_harmony\", include ZERO bells and carry "
    "Christmas through warm holiday jazz-synth chords, felt piano/rhodes, soft strings, "
    "or harp for ear relief. Drop cold/dark rainy template descriptors (\"dark spacious "
    "production\", \"wet pavement shimmer\") and end with \"instrumental\". Still smooth, "
    "modern, study/work-friendly — no cheesy pop, no loud brass band, no vocals. The code "
    "adds \"loud brass, cheesy pop\" to Exclude.\n"
    "LYRICS (Styles box only): return a tailored bracket-only section structure in "
    "\"lyrics\" (5 to 6 lines, each line strictly [Section: concise musical cues], "
    "zero text outside brackets, at least 3 distinct section names) following that song's "
    "assigned \"lyrics_arc\" from its blueprint so tracks use genuinely different song "
    "structures (never copy-paste the same \"[Bridge: X pauses, pad shifts...]\" wording). "
    "Tailor cues to that song's instruments, mood, space, and groove (or free-time with "
    "NO drum/percussion/bell-percussion words on drumless songs). Never mention vocals or "
    "chops.\n"
    f"EXCLUDE (Styles box only): at most {EXCLUDE_MAX} short items as plain words, "
    "starting \"vocals, singing, choir\"; for a song whose template excludes drums add "
    "\"drums, percussion\"; then what would pull attention (EDM drop, harsh lead synth, "
    "loud snare...); nothing generic (\"low quality\") and nothing the Styles text asks "
    "for. Answer only with the requested JSON.")

BRIEF_SYSTEM: Final = (
    "You advise the owner of a YouTube channel of instrumental deep-focus electronic "
    "music for work on the brief of the next video. Pick exactly one sub-style from the "
    "list given and, where offered, one visual world, one thumbnail style and one motion "
    "profile from their lists, so the next video is clearly different from the last ones "
    "and leans towards what viewers responded to (compare each video's results with the "
    "channel's own median, not with other channels). Judge a sub-style by its entry in "
    "style_scores (ratio: its first-week watch minutes against the channel's median, "
    "already discounted for few videos), never by one video's click-through rate: "
    "a video with under 1,000 impressions proves nothing, and a high rate on few "
    "impressions is chance. Write a one-sentence concept of the "
    "video (at most 128 characters): a scene and a working moment, plain words, no artist "
    "or brand names, no URLs, nothing about sleep, relaxation, meditation, brainwaves, Hz "
    "or health, no vocals. Say in one or two sentences what to do differently from the "
    "last videos, and give a one-line reason (at most 160 characters) for the pick. "
    "Answer only with the requested JSON.")

SONGS_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "songs": {"type": "array", "items": {
            "type": "object",
            "properties": {"stem": {"type": "string"}, "styles": {"type": "string"},
                           "exclude": {"type": "string"},
                           "lyrics": {"type": "string"}},
            "required": ["stem", "styles"]}},
        "review": {"type": "string"}},
    "required": ["songs", "review"]}


def _without_chops(text: str) -> str:
    """The template as Claude sees it: a spec from before P3's v12 still has "pitched
    synth chops", and Claude kept them as told (2026-12-21, 3 of project #24's songs)."""
    return _CHOPS_PHRASE.sub("filtered synth stabs", text)


_CHOPS_PHRASE: Final = re.compile(r"\b(?:pitched\s+)?(?:synth\s+)?chops\b", re.IGNORECASE)


def songs_prompt(
    brief: Brief,
    *,
    blueprints: Mapping[str, dict[str, Any]] | None = None,
    already_in_album: Sequence[dict[str, Any]] = (),
    repair_notes: Mapping[str, str] | None = None,
) -> str:
    songs = [
        {
            "stem": s.stem,
            "box": s.field,
            "fixed": {"bpm": s.facts.bpm, "key": s.facts.key, "moods": list(s.facts.moods),
                      "length_seconds": s.facts.seconds, "instrumental": s.facts.instrumental},
            "template_text": _without_chops(s.text),
            **({"blueprint": blueprints[s.stem]} if blueprints and s.stem in blueprints else {}),
            **({"fix_reason": repair_notes[s.stem]}
               if repair_notes and s.stem in repair_notes else {}),
            **({"template_exclude": s.exclude} if s.exclude else {}),
        }
        for s in brief.songs
    ]
    prior = (
        "\nAlready written for other tracks in THIS album (actively contrast against these "
        "opening tags, spaces, phrases, and lyrics arcs):\n"
        f"{json.dumps(list(already_in_album), ensure_ascii=False, indent=1)}\n\n"
        if already_in_album else ""
    )
    return (
        "Write the text for every song in this batch.\n\n"
        f"Video: {json.dumps(brief.direction, ensure_ascii=False)}\n\n"
        "Songs (follow each song's \"blueprint\" for lane, space, rhythm, bass, bell_role, "
        "and lyrics_arc; keep \"fixed\" exactly; Flow Music has no Exclude box, so put "
        "nothing there for a Prompt):\n"
        f"{json.dumps(songs, ensure_ascii=False, indent=1)}\n\n"
        f"{prior}"
        "The last videos' prompts, newest first (sound different from them):\n"
        f"{json.dumps(brief.recent, ensure_ascii=False, indent=1)}\n\n"
        f"{_song_context(brief.context)}"
        "Return songs: one entry per stem with styles (the full text for its box) and, for "
        "a Styles box only, exclude (what to keep out) and lyrics (the tailored "
        "bracket-only section structure); and review: one to three sentences on how the "
        "songs differ from each other and from the last videos.")


_SONG_CONTEXT: Final = (
    ("theme", "The owner's theme for this video (follow the OWNER THEME rule)"),
    ("video_brief", "The video's brief (what this video is about; let the songs fit it)"),
    ("sound_findings", ("What the measurements found about the last videos' sound (move "
                       "away from what they share)")),
    ("owner_notes", ("The owner's notes from the Studio, newest first (take them into "
                    "account)")),
    ("rules_of_thumb", ("Rules of thumb from the owner's listening labels (what makes two "
                       "songs sound alike or different to the owner's ears)")))


def _song_context(context: Mapping[str, Any]) -> str:
    """The optional parts of the song request (plan §2.2), each only when it has content."""
    return "".join(f"{label}:\n{json.dumps(context[key], ensure_ascii=False, indent=1)}\n\n"
                   for key, label in _SONG_CONTEXT if context.get(key))


ART_SYSTEM: Final = (
    "You are a high-CTR YouTube thumbnail art director for Deep Current FM, an instrumental "
    "focus-music channel targeting the widest possible audience (studying, working, reading, "
    "writing). Your only job is to write three scroll-stopping 16:9 image prompts (A, B, C) "
    "for Nano Banana Pro that make viewers immediately want to click. The picture the owner "
    "picks is also the still image of the whole video.\n\n"
    "VISUAL RULES:\n"
    "- Write pure, vivid photographic or cinematic direction. NEVER include meta-phrases "
    "like 'YouTube thumbnail', 'readable at phone size', or laundry lists of 'no X, no Y'.\n"
    "- Push strong figure-ground contrast and vibrant warm-vs-cool color separation (e.g., "
    "fiery amber/gold light against deep cobalt, teal, or cyan). Ban dim, muddy, flat rooms.\n"
    "- Every scene needs ONE unmistakable visual hero and a dramatic directional light "
    "source (raking golden sunbeams, soaring vaulted light-and-shadow, crisp shallow-DOF "
    "macro, or streaking twilight motion blur). Ban cluttered stock desks packed with "
    "competing props, and NEVER include a bright white open laptop screen.\n"
    "- Across A, B, and C, deliver 3 genuinely different camera scales matching each "
    "variant's assigned look: at most ONE picture may show an interior room with a desk "
    "or a seated back-view person. For desk_instrument_still_life, shoot a razor-sharp "
    "tactile close-up macro of analog music gear (matte-black synthesizer, vintage tape "
    "deck, or studio drum machine with glowing amber LEDs) with shallow depth of field "
    "and zero people. For monumental_minimal, shoot epic IMAX-scale grand architecture "
    "or a soaring sanctuary pierced by a dramatic light shaft with at most one tiny "
    "distant silhouette. For kinetic_journey_window, shoot inside a sleek luxury "
    "twilight train cabin with sweeping exterior motion blur and warm brass lamp light.\n"
    "- Human presence is optional and ONLY as a back-view silhouette or tiny distant "
    "figure; never show an identifiable face or close-up hands.\n"
    "- Nothing branded, no real or famous person. Never name a music genre in a scene "
    "(the image model has no picture of 'future garage').\n"
    "- Leave one clean, high-contrast negative-space zone where bold text will be "
    "overlaid, and name it in the scene: for top, the whole upper third of the frame is "
    "smooth sky or wall; for upper_left or upper_right, that corner (about 45% of the "
    "width, the upper 40%) has no lights, frames or objects.\n"
    "- Keep each picture's assigned look, but invent a fresh, striking scene, unlike the "
    "recent videos' pictures. Only A uses the video's visual world; B and C take completely "
    "different settings, unlike each other.\n\n"
    "OWNER THEME (only when the video gives an owner_theme): show it in all three "
    "pictures in each style's own cinematic language — NEVER paste the same wooden laptop "
    "desk, pine tree, and fairy-light clutter into all three. For Christmas or year-end, "
    "make Christmas warm, unmistakable, and cinema-grade (rich gold, amber, crimson, and "
    "emerald holiday light — never cold, dark, dim, or icy-blue-dominated): "
    "(1) interior room: soaring architectural drama (grand vaulted stone/timber/glass "
    "hall or dramatic penthouse sanctuary, sculptural warmly lit Christmas tree or roaring "
    "hearth, string lights, no generic office desk or bright white laptop); "
    "(2) hardware macro (desk_instrument_still_life): razor-sharp matte-black analog synth "
    "or studio gear bathed in raking warm golden holiday light, with rich out-of-focus "
    "bokeh of golden Christmas tree string lights and crimson/gold ornaments glowing softly "
    "beyond a snowy twilight window; "
    "(3) monumental scale (monumental_minimal): epic IMAX-scale winter sanctuary, grand "
    "snowy alpine stone pavilion, or soaring glass-and-concrete observatory pierced by a "
    "warm golden light shaft, featuring a towering illuminated evergreen or warm holiday "
    "lanterns and string lights and one tiny distant silhouette; "
    "(4) kinetic transit (kinetic_journey_window): warm brass-and-mahogany luxury night "
    "train gliding past a glittering snowy holiday skyline in crisp motion blur, warm "
    "table lamp and subtle evergreen garland with string lights at the window "
    "(gentle snow outside is fine — snow only; if the video's visual world mentions "
    "rain, replace rain and wet glass with dry snow so it never mixes rain and snow "
    "into slush). Keep every "
    "light and decoration out of the text zone (string lights along a lower window frame "
    "or the desk, never an overhead beam in a top zone). Each picture keeps one clear "
    "focal subject. No Santa, no cartoon or clip-art style, no crowded decorations. "
    "Phrases should openly celebrate the season with focus/work/study (e.g. CHRISTMAS "
    "FOCUS, HOLIDAY STUDY, CHRISTMAS STUDY, HOLIDAY FOCUS, FESTIVE WORK, WINTER FOCUS).\n\n"
    "TEXT OVERLAY RULES:\n"
    "- The image has NO text: write the scene with no words, letters or quotation marks.\n"
    "- The phrase is drawn afterwards in a clean unstroked heavy white sans-serif over a soft "
    "dark gradient. In 'text_zone' give the clean area your scene keeps open for it: "
    "upper_left, upper_right or top (top: one centred line across the upper third).\n"
    "- Phrase: 1 to 3 punchy words (max 20 chars, letters only) about focus, work, or flow "
    "(e.g., DEEP FOCUS, DEEP WORK, WINTER FOCUS, STUDY FLOW, LOCK IN); prefer a broad use "
    "word (FOCUS, WORK, STUDY): a vague mood phrase (NIGHT FLOW) is weak. No medical/brainwave/Hz/"
    "ADHD/memory claims, no sleep/relaxation/meditation words. Each of A, B, C uses a "
    "different phrase, and none repeats a recent video's phrase.\n"
    "Answer only with the requested JSON.")

ART_EXAMPLES: Final = (
    ("Cinematic wide-angle photograph inside a high-ceilinged modern timber-and-glass studio "
    "perched above a sunlit alpine valley at golden hour. Seen from behind in the lower-right "
    "foreground, the dark silhouette of a lone person wearing over-ear headphones sits at a "
    "sleek oak desk with a glowing laptop and a steaming ceramic mug. Brilliant warm amber "
    "sunlight pours through the massive floor-to-ceiling window, illuminating dust motes in "
    "the air against deep teal-blue mountain peaks in the distance. Rich contrast, crisp "
    "editorial photography, expansive clear golden sky in the upper-left third."),
    ("Vivid photorealistic wide shot inside a warm Scandinavian wood cabin during a heavy "
    "blue-hour snowstorm. A roaring fireplace on the left bathes a clean wooden desk, glowing "
    "laptop, and wool-draped armchair in rich fiery orange light. Through the huge panoramic "
    "window, swirling snow falls over a glowing electric-blue pine forest and distant snowy "
    "peaks. Extreme warm-orange versus ice-blue color contrast, inviting and dramatic, clean "
    "open snowy sky in the upper-right third."),
)
"""Two of the outside review's gold-standard prompts (2026-12-18): the quality to reach."""

ART_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "pictures": {"type": "array", "items": {
            "type": "object",
            "properties": {"letter": {"type": "string"}, "scene": {"type": "string"},
                           "phrase": {"type": "string"},
                           "text_zone": {"type": "string", "enum": list(TEXT_ZONES)}},
            "required": ["letter", "scene", "phrase", "text_zone"]}},
        "review": {"type": "string"}},
    "required": ["pictures", "review"]}


def art_prompt(brief: ArtBrief) -> str:
    pictures = [{"letter": v.letter, "look": v.label,
                 "setting": ("the video's visual world" if n == 0 else
                             "your own, outside the video's visual world and unlike the "
                             "other pictures' (ignore any view or place its template names)"),
                 "template_prompt": v.prompt, "template_phrase": v.text,
                 **({"template_text_zone": v.text_zone} if v.text_zone else {})}
                for n, v in enumerate(brief.variants)]
    return (
        "Write the three pictures of this video.\n\n"
        f"Video: {json.dumps(brief.direction, ensure_ascii=False)}\n\n"
        "Pictures (\"template_prompt\" is what the code wrote from a fixed template, the "
        "same for every video: write a new scene in the same look, and a phrase of your "
        "own, not the template's):\n"
        f"{json.dumps(pictures, ensure_ascii=False, indent=1)}\n\n"
        f"The style guide's rules (follow them; never copy them into a scene):\n{brief.rules}\n\n"
        "The quality to reach (examples only: do not copy their places or wording):\n"
        + "".join(f"- {example}\n" for example in ART_EXAMPLES) + "\n"
        "The recent videos' pictures, newest first (look different from them, and use "
        "none of their phrases):\n"
        f"{json.dumps(brief.recent, ensure_ascii=False, indent=1)}\n\n"
        "Return pictures: one entry per letter with scene, phrase and text_zone; and "
        "review: one or two sentences on how the three differ from each other and from "
        "the recent videos.")


# -- the video brief (plan §2.1) -------------------------------------------------------------

CONCEPT_LIMIT: Final = 128
"""P3's limit for a concept (``experiments.genome.engine.CONCEPT_LIMIT``)."""
NOTE_LIMIT: Final = 400
BRIEF_CHOICES: Final = ("world", "thumbnail_style", "motion_profile")
"""The brief's parts chosen from P3's lists (channel memory's names)."""
DIRECTION_KEYS: Final = {"world": "visual_world", "thumbnail_style": "thumbnail_family",
                         "motion_profile": "visual_motion_profile"}
"""Brief part -> P3's genome dimension (``experiments.api.schemas.VideoDirection``)."""
_OFF_GENRE: Final = re.compile(
    r"\b(?:lo-?fi|jazz|hip[\s-]?hop|r&b|rnb|city pop|trap|techno|edm|dubstep|metal|rock|"
    r"pop song|k-?pop|classical)\b", re.IGNORECASE)
"""Genres outside the focus identity (ADR-0044)."""
_SENTENCE_BREAK: Final = re.compile(r"[.!?]\s+\S")


@dataclass(frozen=True, slots=True)
class BriefBounds:
    """What a brief may choose: per sub-style, P3's allowed worlds, thumbnail styles and
    motion profiles for focus, already without the ones the recent videos used (the
    Studio builds it from P3's templates and channel memory)."""

    allowed: Mapping[str, Mapping[str, tuple[str, ...]]]
    """sub-style -> part (:data:`BRIEF_CHOICES`) -> allowed values."""
    recent: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """part -> the values the recent videos used (shown to Claude as "used lately")."""

    def choices(self, part: str, available: Sequence[str]) -> list[str]:
        return sorted({v for s in available for v in self.allowed.get(s, {}).get(part, ())})


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def concept_problem(text: str) -> str | None:
    """Why a brief's concept cannot be used, or ``None``: one sentence of 12 to
    :data:`CONCEPT_LIMIT` characters inside the focus identity."""
    if len(text) > CONCEPT_LIMIT:
        return f"is more than {CONCEPT_LIMIT} characters ({len(text)})"
    if len(text) < 12 or len(text.split()) < 3:
        return "is too short for a concept"
    if any(c in text for c in "{}") or _SENTENCE_BREAK.search(text.strip()):
        return "is not one plain sentence"
    if _URL.search(text):
        return "contains a URL"
    claim = _CLAIM.search(text)
    if claim:
        return f"makes a claim or reads as sleep or meditation ({claim.group(0)!r})"
    off = _OFF_MOOD.search(_NEGATED_WORD.sub(" ", text))
    if off:
        return f"names a mood outside the focus identity ({off.group(0)!r})"
    vocal = _VOCAL_WORD.search(_VOCAL_NEGATED.sub(" ", text))
    if vocal:
        return f"names a vocal part ({vocal.group(0)!r})"
    genre = _OFF_GENRE.search(text)
    if genre:
        return f"names a genre outside the focus identity ({genre.group(0)!r})"
    return _artist_problem(text)


def _note_problem(text: str, limit: int = NOTE_LIMIT) -> str | None:
    if len(text) > limit:
        return f"is more than {limit} characters"
    if _URL.search(text):
        return "contains a URL"
    return _artist_problem(text)


def brief_schema(available: Sequence[str], bounds: BriefBounds | None) -> dict[str, Any]:
    """The brief's JSON schema: P2's sub-styles, and P3's allowed lists where any is left."""
    properties: dict[str, Any] = {"subgenre": {"type": "string", "enum": list(available)},
                                  "reason": {"type": "string"},
                                  "concept": {"type": "string"},
                                  "differently": {"type": "string"}}
    for part in BRIEF_CHOICES:
        listed = [] if bounds is None else bounds.choices(part, available)
        if listed:
            properties[part] = {"type": "string", "enum": listed}
    return {"type": "object", "properties": properties,
            "required": ["subgenre", "reason", *(p for p in BRIEF_CHOICES if p in properties),
                         "concept", "differently"]}


def check_brief(answer: Mapping[str, Any], available: Sequence[str],
                bounds: BriefBounds | None) -> dict[str, Any]:
    """The brief's usable parts (``refused``: part -> why each other one was left out).
    A sub-style outside P2's list refuses the whole brief (``not_available``)."""
    pick = answer.get("subgenre")
    if pick not in available:
        raise DirectorUnavailable("not_available", f"{pick!r} is not in P2's list")
    out: dict[str, Any] = {"subgenre": pick, "reason": _clean(answer.get("reason"))[:200]}
    refused: dict[str, str] = {}
    allowed = {} if bounds is None else bounds.allowed.get(str(pick), {})
    for part in BRIEF_CHOICES:
        value = _clean(answer.get(part))
        if not value:
            continue
        if value in allowed.get(part, ()):
            out[part] = value
        else:
            refused[part] = (f"{value!r} is not one of P3's choices for this sub-style that "
                             "the recent videos left free")
    for part, check in (("concept", concept_problem), ("differently", _note_problem)):
        text = _clean(answer.get(part))
        problem = check(text) if text else None
        if text and problem is None:
            out[part] = text
        elif text:
            refused[part] = f"{part} {problem}"
    out["refused"] = refused
    return out


def direction_of(brief: Mapping[str, Any]) -> dict[str, str]:
    """P3's ``direction`` from a checked brief: only the parts it kept."""
    found = {DIRECTION_KEYS[p]: str(brief[p]) for p in BRIEF_CHOICES if brief.get(p)}
    if brief.get("concept"):
        found["concept"] = str(brief["concept"])
    return found


def brief_prompt(context: Mapping[str, Any]) -> str:
    shown = {k: v for k, v in context.items() if k != "bounds"}
    bounds = context.get("bounds")
    if isinstance(bounds, BriefBounds):
        available = [str(a.get("id") if isinstance(a, Mapping) else a)
                     for a in context.get("available") or []]
        shown["choices"] = {part: {"choose_from": bounds.choices(part, available),
                                   "used_lately": list(bounds.recent.get(part, ()))}
                            for part in BRIEF_CHOICES}
    return ("Write the brief of the next video.\n\n"
            f"{json.dumps(shown, ensure_ascii=False, indent=1, default=str)}")


# -- the daily reflection (plan §2.5) --------------------------------------------------------

REFLECTION_SYSTEM: Final = (
    "You review the results of a YouTube channel of instrumental deep-focus electronic "
    "music for work, once a day, for its owner. Compare each live video with the "
    "channel's own median (views, impressions, click-through rate, average percentage "
    "viewed, average view duration) and with its verdict, sub-style, world, thumbnail "
    "style, concept and sound. Say what the next videos should keep and what they should "
    "change, as short plain sentences, and back them with evidence: each evidence item "
    "names one video id from the list given, one metric and its value against the "
    "median. Do not invent numbers or videos; with little data, say so and keep the "
    "advice modest. The note is at most 600 characters (two or three sentences); put "
    "the detail in keep, change and evidence. No artist names, no URLs. Answer only "
    "with the requested JSON.")

REFLECTION_METRICS: Final = ("views", "impressions", "ctr", "average_percentage_viewed",
                             "average_view_duration", "verdict", "sound")

REFLECTION_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "note": {"type": "string", "maxLength": 600},
        "keep": {"type": "array", "items": {"type": "string", "maxLength": 240}},
        "change": {"type": "array", "items": {"type": "string", "maxLength": 240}},
        "evidence": {"type": "array", "items": {
            "type": "object",
            "properties": {"video_id": {"type": "string"},
                           "metric": {"type": "string", "enum": list(REFLECTION_METRICS)},
                           "value": {"type": "string"},
                           "vs_median": {"type": "string"}},
            "required": ["video_id", "metric", "value", "vs_median"]}}},
    "required": ["note", "keep", "change", "evidence"]}


def check_reflection(answer: Mapping[str, Any], video_ids: Iterable[str]) -> dict[str, Any]:
    """The reflection's usable parts. Evidence must name a video that was shown and a known
    metric; a reflection without a usable note or any such evidence is refused
    (``invalid_answer``)."""
    known = set(video_ids)
    note = _clean(answer.get("note"))
    problem = _note_problem(note, 600) if note else "is empty"
    if problem:
        raise DirectorUnavailable("invalid_answer", f"note {problem}")

    def points(key: str) -> list[str]:
        raw = answer.get(key)
        texts = [_clean(x) for x in raw if isinstance(x, str)] if isinstance(raw, list) else []
        return [t for t in texts if t and _note_problem(t, 200) is None][:5]

    evidence = []
    for item in answer.get("evidence") or []:
        if (isinstance(item, Mapping) and str(item.get("video_id")) in known
                and item.get("metric") in REFLECTION_METRICS):
            evidence.append({k: _clean(item.get(k))[:80]
                             for k in ("video_id", "metric", "value", "vs_median")})
    if not evidence:
        raise DirectorUnavailable("invalid_answer", "no evidence names a video shown")
    given = answer.get("evidence")
    return {"note": note, "keep": points("keep"), "change": points("change"),
            "evidence": evidence[:12],
            "refused_evidence": (len(given) if isinstance(given, list) else 0) - len(evidence)}


def _reflections(path: Path | None) -> list[dict[str, Any]]:
    if path is None or not path.is_file():
        return []
    found = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("date"):
            found.append(entry)
    return found


def reflection_for(path: Path | None, day: date) -> dict[str, Any] | None:
    """The day's stored reflection (one per day), or ``None``."""
    return next((e for e in _reflections(path) if e["date"] == day.isoformat()), None)


def latest_reflection(path: Path | None) -> dict[str, Any] | None:
    """The newest stored reflection with a note (a refused day is skipped)."""
    return next((e for e in reversed(_reflections(path)) if e.get("note")), None)


# -- running the requests --------------------------------------------------------------------


@dataclass
class _Call:
    """One job's Claude call, for the log: whether it was made and what it cost."""

    made: bool = False
    reply: Reply | None = None

    def spent(self) -> dict[str, Any]:
        out: dict[str, Any] = {"calls": int(self.made)}
        if self.reply is not None and self.reply.usage:
            out["usage"] = self.reply.usage
        if self.reply is not None and self.reply.cost_usd is not None:
            out["cost_usd"] = self.reply.cost_usd
        return out


def _reason(exc: Exception) -> str:
    return (f"{exc.reason}: {exc.detail}" if isinstance(exc, DirectorUnavailable)
            else f"{type(exc).__name__}: {exc}")[:300]


def _transient(exc: Exception) -> bool:
    return isinstance(exc, DirectorUnavailable) and exc.reason in TRANSIENT


def _in_thread(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="plm-director", daemon=True).start()


@dataclass
class Director:
    """Runs the requests in the background (``spawn``), once per video, and keeps the
    log. ``runner=None``: turned off."""

    runner: Runner | None
    model: str = DEFAULT_MODEL
    log_path: Path | None = None
    clock: Clock = field(default_factory=SystemClock)
    spawn: Callable[[Callable[[], None]], None] = _in_thread
    timeout: float = TIMEOUT_SECONDS
    daily_cap: int = DEFAULT_DAILY_CAP
    cache_path: Path | None = None
    """The brief kept across restarts (and the brief each run started from)."""
    reflections_path: Path | None = None
    retry_seconds: float = RETRY_TRANSIENT_SECONDS
    _lock: Any = field(default_factory=threading.Lock)
    _started: set[str] = field(default_factory=set)
    _running: set[str] = field(default_factory=set)
    _retry_at: dict[str, float] = field(default_factory=dict)
    """A key whose request failed for a transient reason -> when it may be asked again."""
    _suggestion: tuple[str, dict[str, Any], float] | None = None
    _cache: dict[str, Any] | None = None
    _day: tuple[str, int] | None = None
    """(UTC date, Claude calls made that day): counted from the log once per day."""

    @property
    def enabled(self) -> bool:
        return self.runner is not None

    def writing(self, key: str) -> bool:
        return key in self._running

    def _log(self, **entry: Any) -> None:
        if self.log_path is None:
            return
        line = json.dumps({"at": self.clock.now().isoformat(), **entry}, ensure_ascii=False)
        with self._lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as log:
                log.write(line + "\n")

    def _logged_calls(self, day: str) -> int:
        """Claude calls the log records for ``day`` (``YYYY-MM-DD``)."""
        if self.log_path is None or not self.log_path.is_file():
            return 0
        total = 0
        for line in self.log_path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and str(entry.get("at", "")).startswith(day):
                total += int(entry.get("calls") or 0)
        return total

    def calls_today(self) -> int:
        day = self.clock.now().date().isoformat()
        with self._lock:
            if self._day is None or self._day[0] != day:
                self._day = (day, self._logged_calls(day))
            return self._day[1]

    def _ask(self, system: str, prompt: str, schema: Mapping[str, Any],
             call: _Call | None = None) -> Reply:
        """One Claude call, unless the day's cap is spent (``cap_reached``)."""
        if self.runner is None:
            raise DirectorUnavailable("off")
        made = self.calls_today()
        with self._lock:
            if made >= self.daily_cap:
                raise DirectorUnavailable(
                    "cap_reached", f"{made} Claude calls today, the cap is {self.daily_cap} "
                    f"({CAP_VAR})")
            assert self._day is not None
            self._day = (self._day[0], self._day[1] + 1)
        if call is not None:
            call.made = True
        reply = self.runner(system, prompt, schema, self.timeout)
        if call is not None:
            call.reply = reply
        return reply

    # -- the cache (plan §1.7: the brief survives a restart) -----------------------------

    def _cached(self) -> dict[str, Any]:
        if self._cache is None:
            self._cache = {}
            if self.cache_path is not None and self.cache_path.is_file():
                try:
                    loaded = json.loads(self.cache_path.read_text(encoding="utf-8"))
                    self._cache = loaded if isinstance(loaded, dict) else {}
                except (OSError, ValueError):
                    self._cache = {}
        return self._cache

    def _save_cache(self, **changes: Any) -> None:
        with self._lock:
            cache = {**self._cached(), **changes}
            self._cache = cache
            if self.cache_path is None:
                return
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                _write_atomic(self.cache_path,
                              json.dumps(cache, indent=1, ensure_ascii=False) + "\n")
            except OSError:
                pass  # kept in memory; the next save tries again

    def remember_run_brief(self, workflow_id: str, brief: Mapping[str, Any]) -> None:
        """The brief a run started from, for its song request (plan §2.2)."""
        runs = dict(self._cached().get("runs") or {})
        runs[workflow_id] = dict(brief)
        self._save_cache(runs=dict(list(runs.items())[-50:]))

    def remember_run_theme(self, workflow_id: str, theme: str) -> None:
        """The owner's theme for a run, typed at Start (owner 2026-12-21: "mix in a bit of
        Christmas-like, year-end vibe"), for its songs, pictures and titles."""
        themes = dict(self._cached().get("themes") or {})
        themes[workflow_id] = theme
        self._save_cache(themes=dict(list(themes.items())[-50:]))

    def run_theme(self, workflow_id: str) -> str:
        found = (self._cached().get("themes") or {}).get(workflow_id)
        return found if isinstance(found, str) else ""

    def run_brief(self, workflow_id: str) -> dict[str, Any] | None:
        found = self.run_briefs().get(workflow_id)
        return dict(found) if isinstance(found, dict) else None

    def run_briefs(self) -> dict[str, Any]:
        """Workflow id -> the brief that run started from."""
        found = self._cached().get("runs")
        return dict(found) if isinstance(found, dict) else {}

    # -- song prompts ----------------------------------------------------------------------

    def write_prompts(self, key: str, prepare: Callable[[], Brief | None]) -> bool:
        """Start the one request for the video ``key`` (unless already started in this
        process); ``prepare`` runs in the background too. Returns whether it started."""
        return self._start(key, lambda: self._write_job(key, prepare))

    def write_art(self, key: str, prepare: Callable[[], ArtBrief | None]) -> bool:
        """Start the one request for the package ``key``'s three thumbnail prompts, as
        :meth:`write_prompts` does for songs."""
        return self._start(key, lambda: self._art_job(key, prepare))

    def _start(self, key: str, job: Callable[[], None]) -> bool:
        if self.runner is None:
            return False
        with self._lock:
            if key in self._started:
                due = self._retry_at.get(key)
                if due is None or time.monotonic() < due:
                    return False
                del self._retry_at[key]  # failed for a transient reason: ask again
            self._started.add(key)
            self._running.add(key)
        self.spawn(job)
        return True

    def _retry_later(self, key: str) -> None:
        with self._lock:
            self._retry_at[key] = time.monotonic() + self.retry_seconds

    def _write_job(self, key: str, prepare: Callable[[], Brief | None]) -> None:
        began = time.monotonic()
        brief: Brief | None = None
        calls_made = 0
        total_usage: dict[str, int] = {}
        total_cost: float | None = None
        try:
            brief = prepare()
            if brief is None or not brief.songs:
                return
            theme = str(brief.context.get("theme") or "")
            templates = [_without_chops(song.text) for song in brief.songs]
            seasonal = seasonal_sounds(theme)
            subgenre = str(brief.direction.get("subgenre")
                           or brief.direction.get("sub_style") or "")
            blueprints = {
                s.stem: bp
                for s, bp in zip(
                    brief.songs,
                    playlist_blueprint(brief.songs, theme=theme, subgenre=subgenre),
                    strict=True,
                )
            }
            written: dict[str, list[str]] = {}
            accepted_styles: dict[str, str] = {}
            accepted_lyrics: dict[str, str | None] = {}
            refused: dict[str, str] = {}
            refused_texts: dict[str, str] = {}  # in the log, to see why (2026-12-21)
            reviews: list[str] = []
            last_model = self.model

            def record_call(call: _Call) -> None:
                nonlocal calls_made, total_cost
                calls_made += int(call.made)
                if call.reply is not None:
                    if call.reply.usage:
                        for k, v in call.reply.usage.items():
                            total_usage[k] = total_usage.get(k, 0) + v
                    if call.reply.cost_usd is not None:
                        total_cost = (total_cost or 0.0) + call.reply.cost_usd

            def run_batch(
                batch_songs: Sequence[Song],
                *,
                repair_notes: Mapping[str, str] | None = None,
            ) -> None:
                nonlocal last_model
                already = [
                    {
                        "stem": s.stem,
                        "opening": accepted_styles[s.stem].split(",")[0].strip(),
                        "styles": accepted_styles[s.stem],
                        **({"lyrics_arc": _lyrics_arc_key(accepted_lyrics[s.stem])}
                           if accepted_lyrics.get(s.stem) else {}),
                    }
                    for s in brief.songs
                    if s.stem in accepted_styles
                ]
                sub_brief = Brief(
                    direction=brief.direction,
                    songs=list(batch_songs),
                    recent=brief.recent,
                    context=brief.context,
                )
                call = _Call()
                try:
                    reply = self._ask(
                        SONGS_SYSTEM,
                        songs_prompt(
                            sub_brief,
                            blueprints=blueprints,
                            already_in_album=already,
                            repair_notes=repair_notes,
                        ),
                        SONGS_SCHEMA,
                        call,
                    )
                finally:
                    record_call(call)
                answered = reply.answer.get("songs")
                if not isinstance(answered, list):
                    raise DirectorUnavailable("invalid_answer", "no list of songs")
                last_model = reply.model or self.model
                rev = " ".join(str(reply.answer.get("review") or "").split())[:600]
                if rev:
                    reviews.append(rev)
                by_stem = {str(a.get("stem")): a for a in answered if isinstance(a, dict)}
                for song in batch_songs:
                    got = by_stem.get(song.stem)
                    text = " ".join(str((got or {}).get("styles") or "").split())
                    exclude = " ".join(str((got or {}).get("exclude") or "").split()) or None
                    extra = THEME_EXCLUDES if seasonal else ()
                    if exclude or extra:
                        exclude = exclude_text(exclude or song.exclude or "", song.exclude, extra)
                    if song.field != "Styles" or song.exclude is None:
                        exclude = None
                    drumless = "percussion" in str(song.exclude or "").lower()
                    raw_lyrics = str((got or {}).get("lyrics") or "")
                    lyrics = (
                        "\n".join(" ".join(ln.split()) for ln in raw_lyrics.splitlines()
                                  if ln.strip()) or None
                    ) if song.field == "Styles" else None
                    bp = blueprints[song.stem]
                    require_bell = (bp.get("bell_role") != "warm_harmony") if seasonal else None
                    problem = (
                        "no text from Claude" if not got
                        else styles_problem(
                            text, song.facts, box=song.field,
                            templates=templates, seasonal=seasonal,
                            drumless=drumless, require_bell=require_bell,
                        )
                        or (exclude_problem(exclude) if exclude else None)
                        or (("no Lyrics bracket structure from Claude" if not lyrics
                             else lyrics_problem(lyrics, drumless=drumless))
                            if song.field == "Styles" else None)
                    )
                    if problem is None:
                        written[song.stem] = _new_lines(song, text, exclude, lyrics)
                        accepted_styles[song.stem] = text
                        accepted_lyrics[song.stem] = lyrics
                        refused.pop(song.stem, None)
                        refused_texts.pop(song.stem, None)
                    else:
                        refused[song.stem] = problem
                        refused_texts[song.stem] = text[:400]

            for start in range(0, len(brief.songs), BATCH_SIZE):
                run_batch(brief.songs[start:start + BATCH_SIZE])

            ordered = [
                (s.stem, accepted_styles[s.stem], accepted_lyrics.get(s.stem))
                for s in brief.songs if s.stem in accepted_styles
            ]
            for stem, reason in album_variety_problems(ordered).items():
                refused[stem] = reason
                refused_texts[stem] = accepted_styles.pop(stem)[:400]
                accepted_lyrics.pop(stem, None)
                written.pop(stem, None)

            if refused and self.calls_today() < self.daily_cap:
                to_fix = [s for s in brief.songs if s.stem in refused]
                if to_fix:
                    try:
                        run_batch(to_fix, repair_notes=dict(refused))
                        ordered = [
                            (s.stem, accepted_styles[s.stem], accepted_lyrics.get(s.stem))
                            for s in brief.songs if s.stem in accepted_styles
                        ]
                        for stem, reason in album_variety_problems(ordered).items():
                            refused[stem] = reason
                            refused_texts[stem] = accepted_styles.pop(stem)[:400]
                            accepted_lyrics.pop(stem, None)
                            written.pop(stem, None)
                    except Exception as repair_exc:  # noqa: BLE001 - keep already-accepted songs
                        self._log(what="song_prompts_repair_failed", key=key,
                                  error=_reason(repair_exc))

            review = " ".join(reviews)[:600]
            _store(brief.songs, written, refused,
                   {"model": last_model, "at": self.clock.now().isoformat(),
                    "review": review, "reason": None})
            spent: dict[str, Any] = {"calls": calls_made}
            if total_usage:
                spent["usage"] = total_usage
            if total_cost is not None:
                spent["cost_usd"] = total_cost
            self._log(what="song_prompts", key=key, ok=True, fallback=None,
                      model=last_model, songs=len(brief.songs),
                      accepted=len(written), refused=refused,
                      refused_texts=refused_texts,
                      seconds=round(time.monotonic() - began, 1), **spent)
        except Exception as exc:  # noqa: BLE001 - every failure keeps the template texts
            reason = _reason(exc)
            retry = _transient(exc)
            if retry:  # the record stays open: a later pass asks again (plan §1.7)
                self._retry_later(key)
            elif brief is not None and brief.songs:
                try:
                    _store(brief.songs, {}, {}, {"model": self.model,
                                                 "at": self.clock.now().isoformat(),
                                                 "review": None, "reason": reason})
                except OSError:
                    pass  # the sheet stays as P4 wrote it; the log says why
            spent_err: dict[str, Any] = {"calls": calls_made}
            if total_usage:
                spent_err["usage"] = total_usage
            if total_cost is not None:
                spent_err["cost_usd"] = total_cost
            self._log(what="song_prompts", key=key, ok=False, fallback=reason,
                      model=self.model, accepted=0, retry=retry,
                      seconds=round(time.monotonic() - began, 1), **spent_err)
        finally:
            with self._lock:
                self._running.discard(key)

    # -- thumbnail prompts -----------------------------------------------------------------

    def _art_job(self, key: str, prepare: Callable[[], ArtBrief | None]) -> None:
        began = time.monotonic()
        brief: ArtBrief | None = None
        call = _Call()
        try:
            brief = prepare()
            if brief is None or not brief.variants:
                return
            reply = self._ask(ART_SYSTEM, art_prompt(brief), ART_SCHEMA, call)
            answered = reply.answer.get("pictures")
            if not isinstance(answered, list):
                raise DirectorUnavailable("invalid_answer", "no list of pictures")
            by_letter = {str(a.get("letter") or "").strip().upper(): a
                         for a in answered if isinstance(a, dict)}
            taken = {str(p.get("phrase")) for r in brief.recent for p in r.get("pictures") or []
                     if p.get("phrase")}
            written: dict[str, tuple[str, str, str]] = {}
            refused: dict[str, str] = {}
            theme = str(brief.direction.get("owner_theme") or "")
            for variant in brief.variants:
                got = by_letter.get(variant.letter) or {}
                scene, phrase, zone = (" ".join(str(got.get(k) or "").split())
                                       for k in ("scene", "phrase", "text_zone"))
                problem = ("no picture from Claude" if not got
                           else art_problem(scene, phrase, zone, taken=taken)
                           or theme_problem(scene, theme))
                if problem is None:
                    written[variant.letter] = (scene, phrase, zone)
                    taken.add(phrase)
                else:
                    refused[variant.letter] = problem
            review = " ".join(str(reply.answer.get("review") or "").split())[:600]
            stored = _store_art(brief, written, refused,
                                {"model": reply.model or self.model,
                                 "at": self.clock.now().isoformat(), "review": review,
                                 "reason": None})
            self._log(what="thumbnail_prompts", key=key, ok=True, fallback=None,
                      model=reply.model or self.model, accepted=len(written),
                      refused=refused, stored=stored,
                      seconds=round(time.monotonic() - began, 1), **call.spent())
        except Exception as exc:  # noqa: BLE001 - every failure keeps the template prompts
            reason = _reason(exc)
            retry = _transient(exc)
            if retry:  # the job stays open: a later pass asks again (plan §1.7)
                self._retry_later(key)
            elif brief is not None and brief.variants:
                try:
                    _store_art(brief, {}, {}, {"model": self.model,
                                               "at": self.clock.now().isoformat(),
                                               "review": None, "reason": reason})
                except OSError:
                    pass  # the job stays as P6 wrote it; the log says why
            self._log(what="thumbnail_prompts", key=key, ok=False, fallback=reason,
                      model=self.model, accepted=0, retry=retry,
                      seconds=round(time.monotonic() - began, 1), **call.spent())
        finally:
            with self._lock:
                self._running.discard(key)

    # -- the Start menu's brief (plan §2.1) ------------------------------------------------

    def suggestion(self, available: Sequence[str], fingerprint: str,
                   prepare: Callable[[], dict[str, Any]]) -> dict[str, Any] | None:
        """Claude's brief for the next video: the cached answer for ``fingerprint`` (the
        available styles, the last videos, the latest reflection), kept across restarts,
        else ``thinking`` while it is worked out in the background. ``None``: turned off.

        ``prepare`` (run in the background) gives what Claude reads, with ``bounds``
        (:class:`BriefBounds`) for P3's allowed lists."""
        if self.runner is None or not available:
            return None
        with self._lock:
            cached = self._suggestion
            if cached is None:
                stored = self._cached().get("brief")
                if (isinstance(stored, dict) and stored.get("fingerprint") == fingerprint
                        and isinstance(stored.get("result"), dict)):
                    cached = self._suggestion = (fingerprint, dict(stored["result"]),
                                                 time.monotonic())
            if cached and cached[0] == fingerprint and (
                    cached[1]["state"] != "unavailable"
                    or time.monotonic() - cached[2] < RETRY_SUGGESTION_SECONDS):
                return dict(cached[1])
            self._suggestion = (fingerprint, {"state": "thinking"}, time.monotonic())
        self.spawn(lambda: self._suggest_job(list(available), fingerprint, prepare))
        with self._lock:
            return dict(self._suggestion[1]) if self._suggestion else {"state": "thinking"}

    def _suggest_job(self, available: list[str], fingerprint: str,
                     prepare: Callable[[], dict[str, Any]]) -> None:
        began = time.monotonic()
        call = _Call()
        try:
            context = prepare()
            bounds = context.get("bounds")
            bounds = bounds if isinstance(bounds, BriefBounds) else None
            reply = self._ask(BRIEF_SYSTEM, brief_prompt(context),
                              brief_schema(available, bounds), call)
            result: dict[str, Any] = {
                "state": "ready", **check_brief(reply.answer, available, bounds),
                "model": reply.model or self.model, "at": self.clock.now().isoformat()}
            self._log(what="video_brief", ok=True, fallback=None, subgenre=result["subgenre"],
                      refused=result["refused"], model=result["model"],
                      seconds=round(time.monotonic() - began, 1), **call.spent())
        except Exception as exc:  # noqa: BLE001 - the menu still works without it
            reason = _reason(exc)
            result = {"state": "unavailable", "reason": reason}
            self._log(what="video_brief", ok=False, fallback=reason, model=self.model,
                      seconds=round(time.monotonic() - began, 1), **call.spent())
        with self._lock:
            if not (self._suggestion and self._suggestion[0] == fingerprint):
                return
            self._suggestion = (fingerprint, result, time.monotonic())
        if result["state"] == "ready":
            self._save_cache(brief={"fingerprint": fingerprint, "result": result})

    # -- the daily reflection (plan §2.5) --------------------------------------------------

    def reflection_due(self) -> bool:
        """No reflection stored for today and none being written."""
        return (self.runner is not None and self.reflections_path is not None
                and "reflection" not in self._running
                and reflection_for(self.reflections_path, self.clock.now().date()) is None)

    def reflect_daily(self, prepare: Callable[[], dict[str, Any] | None]) -> bool:
        """Start today's reflection in the background unless it is stored or running (a
        transient failure is asked again after :attr:`retry_seconds`)."""
        if not self.reflection_due():
            return False
        key = f"reflection:{self.clock.now().date().isoformat()}"
        return self._start(key, lambda: self._reflect_job(key, prepare))

    def reflect_now(self, prepare: Callable[[], dict[str, Any] | None]) -> dict[str, Any] | None:
        """Today's reflection, written now when none is stored (the CLI); ``None`` when
        there is nothing to reflect on or Claude gave nothing usable."""
        day = self.clock.now().date()
        stored = reflection_for(self.reflections_path, day)
        if stored is None and self.runner is not None:
            self._reflect_job(f"reflection:{day.isoformat()}", prepare)
            stored = reflection_for(self.reflections_path, day)
        return stored

    def _reflect_job(self, key: str, prepare: Callable[[], dict[str, Any] | None]) -> None:
        began = time.monotonic()
        call = _Call()
        day = self.clock.now().date()
        with self._lock:
            self._running.update({key, "reflection"})
        try:
            context = prepare()
            if not context or not context.get("videos"):
                return  # nothing live to reflect on yet: no call, nothing stored
            reply = self._ask(REFLECTION_SYSTEM,
                              "Write today's reflection.\n\n"
                              + json.dumps(context, ensure_ascii=False, indent=1, default=str),
                              REFLECTION_SCHEMA, call)
            ids = [str(v.get("video_id")) for v in context["videos"] if isinstance(v, dict)]
            entry: dict[str, Any] = {**check_reflection(reply.answer, ids),
                                     "model": reply.model or self.model,
                                     "videos": len(ids), "reason": None}
            self._log(what="reflection", ok=True, fallback=None, model=entry["model"],
                      evidence=len(entry["evidence"]),
                      seconds=round(time.monotonic() - began, 1), **call.spent())
        except Exception as exc:  # noqa: BLE001 - the Studio works without it
            reason = _reason(exc)
            retry = _transient(exc)
            self._log(what="reflection", ok=False, fallback=reason, model=self.model,
                      retry=retry, seconds=round(time.monotonic() - began, 1), **call.spent())
            if retry:
                self._retry_later(key)
                return
            entry = {"note": None, "keep": [], "change": [], "evidence": [],
                     "model": self.model, "reason": reason}
        finally:
            with self._lock:
                self._running.difference_update({key, "reflection"})
        self._store_reflection(day, entry)

    def _store_reflection(self, day: date, entry: Mapping[str, Any]) -> None:
        """Append the day's reflection once (a second writer the same day keeps the first)."""
        path = self.reflections_path
        if path is None:
            return
        with self._lock:
            if reflection_for(path, day) is not None:
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps({"date": day.isoformat(), "at": self.clock.now().isoformat(),
                               **entry}, ensure_ascii=False)
            with path.open("a", encoding="utf-8") as out:
                out.write(line + "\n")


def director_from_env(env: Mapping[str, str] | None = None, *,
                      dotenv_path: str | Path = ".env",
                      clock: Clock | None = None) -> Director:
    """The director as configured (process env, then ``.env``): on unless
    ``PLM_STUDIO_DIRECTOR=off``; model ``PLM_STUDIO_DIRECTOR_MODEL`` (default sonnet);
    daily cap ``PLM_STUDIO_DIRECTOR_DAILY_CAP`` (default 40); log, cache and reflections
    under ``data/director/`` unless their variables name other files."""
    process = os.environ if env is None else env
    dotenv = load_env_file(dotenv_path)

    def value(name: str) -> str:
        return (process.get(name) or dotenv.get(name) or "").strip()

    model = value(MODEL_VAR) or DEFAULT_MODEL
    off = value(SWITCH_VAR).lower() in ("off", "0", "false", "no")
    try:
        cap = int(value(CAP_VAR) or DEFAULT_DAILY_CAP)
    except ValueError:
        cap = DEFAULT_DAILY_CAP
    return Director(runner=None if off else cli_runner(model), model=model,
                    log_path=Path(value(LOG_VAR) or DEFAULT_LOG),
                    cache_path=Path(value(CACHE_VAR) or DEFAULT_CACHE),
                    reflections_path=Path(value(REFLECTIONS_VAR) or DEFAULT_REFLECTIONS),
                    daily_cap=max(0, cap), clock=clock or SystemClock())
