"""What the Claude director reads (variety plan 2026-11-28 §2.1, §2.2, §2.5), from channel
memory and the stored measurements, in plain terms.

Everything here is read-only and deterministic: it turns channel memory rows
(:class:`~plm_platform.channel_memory.VideoMemory`), P9's per-video performance
(``analytics.storage.performance.performance_by_video``), P6's sound checks and the owner's
Studio notes into the small JSON the director sends, and builds the brief's bounds from P3's
own templates and recency rules (``experiments.genome.engine``), so the Studio offers only
what P3 would honour. The checks of Claude's answers live in :mod:`.director`.
"""

from __future__ import annotations

import importlib
import statistics
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Final

from ..channel_memory import MemoryWindows, VideoMemory, recent_values
from .director import BRIEF_CHOICES, BriefBounds

__all__ = [
    "SOUND_FEATURES",
    "brief_bounds",
    "channel_median",
    "contrast_findings",
    "label_rules",
    "owner_notes",
    "reflection_context",
    "sound_findings",
    "video_rows",
]

GENRE: Final = "focus_electronic"
_PARTS: Final = {"world": ("visual_world", "visual_world"),
                 "thumbnail_style": ("thumbnail_family", "thumbnail_style"),
                 "motion_profile": ("visual_motion_profile", "motion_profile")}
"""Brief part -> (P3's genome dimension, channel memory's attribute)."""
SOUND_FEATURES: Final[tuple[tuple[str, str, str, str], ...]] = (
    ("bpm", "tempo", "faster", "slower"),
    ("energy", "energy", "more energetic", "calmer"),
    ("spectral_centroid_mean", "brightness", "brighter", "darker"),
    ("onset_density", "rhythmic density", "busier", "sparser"),
    ("spectral_flatness_mean", "noisiness", "noisier (more texture, less tone)",
     "purer in tone"),
)
"""(feature in the sound fingerprint, plain name, above the median, below it)."""
NOTICEABLE: Final = 0.10
"""A video's feature this far from the channel's median is worth saying."""
CLUSTERED: Final = 0.04
"""The last videos within this much of each other on a feature sound alike on it."""


def brief_bounds(rows: Sequence[VideoMemory], windows: MemoryWindows,
                 available: Iterable[str]) -> BriefBounds | None:
    """Per available sub-style, P3's worlds, thumbnail families and motion profiles for
    focus without the ones its recent rules refuse (the last ``world`` videos' worlds; for
    the others the last :func:`~experiments.genome.engine.packaging_gap` videos'); ``None``
    when P3's templates cannot be read."""
    try:
        from experiments.genome.engine import default_template_library, packaging_gap
    except ImportError:
        return None
    library = default_template_library()
    recent = {"world": recent_values(rows, "visual_world", windows.world),
              "thumbnail_style": recent_values(rows, "thumbnail_style"),
              "motion_profile": recent_values(rows, "motion_profile")}
    allowed: dict[str, dict[str, tuple[str, ...]]] = {}
    for subgenre in available:
        template = library.for_subgenre(GENRE, subgenre)
        allowed[subgenre] = {}
        for part in BRIEF_CHOICES:
            dimension = _PARTS[part][0]
            listed = tuple(template.alternatives.get(dimension)
                           or (getattr(template.genome, dimension),))
            refused = (recent[part] if part == "world"
                       else recent[part][:packaging_gap(len(listed))])
            allowed[subgenre][part] = tuple(v for v in listed if v not in refused)
    shown = {part: tuple(dict.fromkeys(values))[:6] for part, values in recent.items()}
    return BriefBounds(allowed=allowed, recent=shown)


def _round(value: Any, digits: int = 3) -> Any:
    return round(float(value), digits) if isinstance(value, (int, float)) else None


def _results(row: VideoMemory) -> dict[str, Any]:
    r = row.results
    if r is None:
        return {}
    found = {"views": r.views, "impressions": r.impressions,
             "ctr_pct": None if r.click_through_rate is None
             else round(r.click_through_rate * 100, 2),
             "average_percentage_viewed": _round(r.average_percentage_viewed, 1),
             "average_view_minutes": None if r.average_view_duration_seconds is None
             else round(r.average_view_duration_seconds / 60, 1)}
    return {k: v for k, v in found.items() if v is not None}


def _sound(row: VideoMemory) -> dict[str, Any]:
    mean = (row.sound_fingerprint or {}).get("mean") or {}
    return {name: _round(mean[key]) for key, name, _, _ in SOUND_FEATURES
            if isinstance(mean.get(key), (int, float))}


def _verdict(found: Mapping[str, Any] | None) -> dict[str, Any]:
    if not found:
        return {}
    out: dict[str, Any] = {}
    verdict = found.get("verdict") or {}
    if verdict.get("latest"):
        out["verdict"] = verdict["latest"].get("verdict")
        out["verdict_history"] = [h.get("verdict") for h in verdict.get("history") or []][-5:]
    retention = (found.get("retention") or {}).get("latest") or {}
    if retention.get("survival_30s_ratio") is not None:
        out["survival_30s"] = _round(retention["survival_30s_ratio"])
    reach = found.get("reach") or {}
    for window in ("last_7_days", "previous_7_days"):
        if (reach.get(window) or {}).get("ctr_pct") is not None:
            out[f"ctr_pct_{window}"] = reach[window]["ctr_pct"]
    return out


def video_rows(rows: Sequence[VideoMemory],
               performance: Mapping[str, Mapping[str, Any]] | None = None,
               limit: int = 10, labels: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """The last ``limit`` videos as Claude reads them, newest first: what was chosen, the
    results, P9's verdicts, the owner's notes and how it sounded."""
    out = []
    for row in rows[:limit]:
        entry: dict[str, Any] = {
            "video_id": row.youtube_video_id, "state": row.state,
            "date": row.at.date().isoformat(), "title": row.title,
            "sub_style": (labels or {}).get(row.subgenre or "", row.subgenre),
            "world": row.visual_world, "thumbnail_style": row.thumbnail_style,
            "motion_profile": row.motion_profile, "concept": row.concept}
        entry = {k: v for k, v in entry.items() if v is not None}
        if results := _results(row):
            entry["results"] = results
        entry.update(_verdict((performance or {}).get(row.youtube_video_id or "")))
        if row.notes:
            entry["owner_notes"] = [str(n.get("note") or "")[:160] for n in row.notes][-3:]
        if sound := _sound(row):
            entry["sound"] = sound
        out.append(entry)
    return out


def channel_median(rows: Sequence[VideoMemory]) -> dict[str, Any]:
    """The channel's own median of each result over its uploaded videos (``videos``: how
    many had any result)."""
    uploaded = [_results(r) for r in rows if r.uploaded]
    out: dict[str, Any] = {"videos": sum(1 for r in uploaded if r)}
    for key in ("views", "impressions", "ctr_pct", "average_percentage_viewed",
                "average_view_minutes"):
        values = [float(r[key]) for r in uploaded if key in r]
        if values:
            out[key] = round(statistics.median(values), 2)
    return out


def owner_notes(notes: Sequence[Mapping[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    """The owner's latest Studio notes, newest first (kind, date, text)."""
    out = []
    for note in reversed(list(notes)):
        text = " ".join(str(note.get("note") or "").split())
        if text:
            out.append({"kind": note.get("kind"), "date": str(note.get("at") or "")[:10],
                        "note": text[:200]})
        if len(out) >= limit:
            break
    return out


def _percent(value: float, median: float) -> str:
    return f"{(value - median) / median * 100:+.0f}%"


def sound_findings(rows: Sequence[VideoMemory], windows: MemoryWindows,
                   newest: int = 3) -> list[str]:
    """Plain sentences on how the last videos sounded, from their sound fingerprints
    (plan §1.3): each of the ``newest`` against the median of the last ``sound`` videos,
    and the features on which the newest ones sit close together."""
    measured = [(r, _sound(r)) for r in rows[:windows.sound]]
    measured = [(r, s) for r, s in measured if s]
    if len(measured) < 2:
        return []
    findings: list[str] = []
    for _, name, above, below in SOUND_FEATURES:
        values = [s[name] for _, s in measured if name in s]
        if len(values) < 2:
            continue
        median = statistics.median(values)
        for row, sound in measured[:newest]:
            value = sound.get(name)
            if value is None or not median or abs(value - median) / abs(median) < NOTICEABLE:
                continue
            findings.append(f"{row.title or row.youtube_video_id or 'a recent video'!r} was "
                            f"{above if value > median else below} than the channel's median "
                            f"({name} {_percent(value, median)})")
        latest = [s[name] for _, s in measured[:newest] if name in s]
        if len(latest) >= 3 and median and (max(latest) - min(latest)) / abs(median) < CLUSTERED:
            findings.append(f"The last {len(latest)} videos sound alike on {name} "
                            f"(within {CLUSTERED:.0%} of each other): move away from it")
    return findings[:10]


def contrast_findings(package: Mapping[str, Any], title: str | None) -> list[str]:
    """P6's cross-video sound check of one video (``render_report.album_texture.
    song_contrast``, plan §1.4) as plain sentences: the album and the songs that sounded
    close to an earlier video's."""
    report = package.get("render_report")
    texture = report.get("album_texture") if isinstance(report, dict) else None
    contrast = texture.get("song_contrast") if isinstance(texture, dict) else None
    if not isinstance(contrast, dict):
        return []
    name = repr(title or package.get("media_package_id") or "a recent video")
    found = []
    for warning in contrast.get("album_warnings") or []:
        if isinstance(warning, dict):
            found.append(f"The album of {name} sounded close to {warning.get('title')!r} "
                         f"(similarity {warning.get('similarity')})")
    for warning in contrast.get("song_warnings") or []:
        if isinstance(warning, dict):
            found.append(f"A song of {name} sounded close to a song of "
                         f"{warning.get('nearest_title')!r} "
                         f"(similarity {warning.get('similarity')})")
    return found[:6]


LABEL_MODULES: Final = ("media_factory.audio.pair_listening",
                        "media_factory.audio.listening_review", "media_factory.audio.labels",
                        "media_factory.audio.listening_labels", "media_factory")
"""Where the Phase 3 listening labels' summary (``label_summary_facts``) may live."""


def label_rules() -> Any:
    """The owner's listening labels summarised as rules of thumb (plan Phase 3), when
    ``label_summary_facts()`` exists in media_factory; ``None`` otherwise."""
    for name in LABEL_MODULES:
        try:
            summary: Callable[[], Any] | None = getattr(
                importlib.import_module(name), "label_summary_facts", None)
        except ImportError:
            continue
        if summary is None:
            continue
        try:
            found = summary()
        except Exception:  # noqa: BLE001 - the prompt works without the labels
            return None
        if isinstance(found, Mapping) and not found.get("labelled_pairs", 1):
            return None  # nothing labelled yet: no rules of thumb to give
        return found or None
    return None


def reflection_context(rows: Sequence[VideoMemory],
                       performance: Mapping[str, Mapping[str, Any]] | None,
                       windows: MemoryWindows, *, briefs: Mapping[str, Any] | None = None,
                       labels: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    """What the daily reflection reads: every live video (uploaded, with a YouTube id)
    against the channel's median, with verdicts, sound and the brief it started from;
    ``None`` when no video is live."""
    live = [r for r in rows if r.uploaded and r.youtube_video_id]
    if not live:
        return None
    videos = video_rows(live, performance, limit=len(live), labels=labels)
    for video, row in zip(videos, live, strict=True):
        brief = (briefs or {}).get(row.workflow_id or "")
        if isinstance(brief, Mapping):
            video["brief"] = {k: brief.get(k) for k in
                              ("subgenre", *BRIEF_CHOICES, "concept", "differently")
                              if brief.get(k)}
    return {"channel_median": channel_median(live), "videos": videos,
            "sound_findings": sound_findings(rows, windows)}
