"""Channel memory: one history of the brand's videos for every "not like the last ones" rule.

Variety plan 2026-11-28 §1.1. Before this module each consumer kept its own history: P2
its autonomous directives (2 sub-styles), P3 every experiment (cancelled runs and other
brands included), P6 its own packages, the Studio the last five experiments. They drifted
apart, and a cancelled run counted as a video. Now P2's sub-style memory, P3's world,
sub-style, arrangement and packaging choices, P6's upload variation check and the
Studio's Start card all read :func:`load_channel_memory`.

A row is one video of the brand:

* ``uploaded``: anchored on P7's publication record (``youtube.publication_records``),
  joined to its P6 package (``media.media_packages``: brand, render report variation,
  album texture evidence, titles, thumbnails), its P3 experiment (genome sub-style,
  visual / thumbnail / title specs, track specs with each song's arrangement) and
  ``analytics.video_metrics`` (views, average view duration, average % viewed).
* ``in_flight``: a run of the brand that is still being made (``ops.pipeline_runs`` not
  cancelled, failed or rejected, and no publication record yet). These are not uploads,
  but a choice made for them is already spoken for: two runs started a day apart must not
  take the same sub-style or world because neither has reached YouTube yet. A cancelled,
  failed or rejected run is never a row.

Rows are newest first: in-flight runs (newest run first), then uploads (newest upload
first). Every part is read-only plain SQL over the shared database, so it runs on
PostgreSQL and on the SQLite harnesses of the unit tests; a schema that is not there (a
phase deployed alone) contributes nothing. No view or table is added (as with the
dashboard, migration ``0037``).

Hooks for the work running beside this one: :attr:`VideoMemory.sound_fingerprint` is
filled by :func:`load_sound_fingerprints` from per-song audio features (plan §1.3, table
``song_audio_features``, keyed by the WAV SHA-256 in :attr:`VideoMemory.song_sha256s`);
:attr:`VideoResults.impressions` and :attr:`VideoResults.click_through_rate` by
:func:`load_performance` (plan §1.2). Both return nothing until those tables exist.

The windows ("recent" = the last N videos) are settings: :class:`MemoryWindows`.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import cache
from io import BytesIO
from pathlib import Path
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from .config import SettingsError
from .dotenv import load_env_file

__all__ = [
    "DEFAULT_WINDOWS",
    "TERMINAL_RUN_STATES",
    "WINDOW_VARS",
    "MemoryWindows",
    "SongArrangement",
    "VideoMemory",
    "VideoResults",
    "attach_notes",
    "brand_for_directive",
    "configured_windows",
    "hash_distance",
    "image_dhash",
    "load_channel_memory",
    "load_performance",
    "load_sound_fingerprints",
    "load_windows",
    "recent_values",
]

TERMINAL_RUN_STATES: Final[tuple[str, ...]] = ("REJECTED", "FAILED", "CANCELLED")
"""Run states that never become a video (``plm_platform.pipeline.states``)."""
TEST_RUN_PREFIX: Final[str] = "pipeline.gate-"
"""Gate runs against the shared database (``dashboard.projects.TEST_RUN_PREFIX``)."""


# -- windows ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MemoryWindows:
    """How many of the latest videos count as "recent" for each rule (plan §1.1)."""

    subgenre: int = 3
    """P2 and the Studio avoid the sub-styles of the last N videos."""
    world: int = 5
    """P3 moves off, and P6 refuses, a visual world of the last N videos."""
    arrangement: int = 8
    """P3 avoids a song's (lead, texture, energy shape) used in the last N videos of the
    same sub-style."""
    titles: int = 20
    """P6 compares titles (and the concept) with the last N videos."""
    sound: int = 10
    """The sound checks compare with the last N videos (plan §1.3/§1.4)."""
    title_skeleton: int = 3
    """No title may repeat the format of the published title of the last N videos. Six
    title formats and three titles per video: more than 3 cannot be met."""

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            if getattr(self, name) < 1:
                raise SettingsError(f"channel memory window {name!r} must be at least 1")


DEFAULT_WINDOWS: Final[MemoryWindows] = MemoryWindows()

WINDOW_VARS: Final[dict[str, str]] = {
    "subgenre": "PLM_MEMORY_SUBGENRE_WINDOW",
    "world": "PLM_MEMORY_WORLD_WINDOW",
    "arrangement": "PLM_MEMORY_ARRANGEMENT_WINDOW",
    "titles": "PLM_MEMORY_TITLES_WINDOW",
    "sound": "PLM_MEMORY_SOUND_WINDOW",
    "title_skeleton": "PLM_MEMORY_TITLE_SKELETON_WINDOW",
}
"""The setting that overrides each window (process environment, then ``.env``)."""


def load_windows(env: Mapping[str, str] | None = None,
                 dotenv_path: str | Path | None = None) -> MemoryWindows:
    """The windows from the process environment, then ``.env``, then the defaults (the
    layering of :func:`plm_platform.config.load_settings`)."""
    layers = (os.environ if env is None else env,
              load_env_file(Path(".env") if dotenv_path is None else dotenv_path))
    values: dict[str, int] = {}
    for name, var in WINDOW_VARS.items():
        raw = next((layer[var].strip() for layer in layers if layer.get(var, "").strip()), None)
        if raw is None:
            continue
        try:
            values[name] = int(raw)
        except ValueError:
            raise SettingsError(f"{var} must be a whole number of videos") from None
    return MemoryWindows(**values)


@cache
def configured_windows() -> MemoryWindows:
    """:func:`load_windows` once per process (settings are read at boot, not per call)."""
    return load_windows()


# -- rows -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SongArrangement:
    """One song's direction from P3 (``track_specs.spec_json``,
    ``creative_latitude.track_arrangement`` and ``bounded_preferences``)."""

    track_spec_id: str
    lead: str | None = None
    texture: str | None = None
    energy_shape: str | None = None
    mood: str | None = None
    scene: str | None = None
    tempo: int | None = None
    key: str | None = None

    @property
    def combo(self) -> tuple[str, str, str] | None:
        """(lead, texture, energy shape), the song's character, when all three are set."""
        if self.lead and self.texture and self.energy_shape:
            return (self.lead, self.texture, self.energy_shape)
        return None


@dataclass(frozen=True, slots=True)
class VideoResults:
    """YouTube's numbers for the video (the newest valid lifetime observation)."""

    views: int | None = None
    average_view_duration_seconds: float | None = None
    average_percentage_viewed: float | None = None
    impressions: int | None = None
    """From :func:`load_performance` (plan §1.2); ``None`` while no reach day is stored."""
    click_through_rate: float | None = None
    """Impression-weighted CTR (0-1) from :func:`load_performance`; ``None`` when unknown."""


@dataclass(frozen=True, slots=True)
class VideoMemory:
    """One video of the brand, as every history rule sees it."""

    state: str
    """``uploaded`` or ``in_flight``."""
    brand_id: str
    at: datetime
    """When it was published (uploaded) or its run started (in flight)."""
    experiment_id: str | None = None
    directive_id: str | None = None
    workflow_id: str | None = None
    media_package_id: str | None = None
    release_manifest_id: str | None = None
    youtube_video_id: str | None = None
    genre: str | None = None
    subgenre: str | None = None
    visual_world: str | None = None
    motion_profile: str | None = None
    thumbnail_style: str | None = None
    """P3's thumbnail family."""
    title_type: str | None = None
    """P3's title archetype."""
    concept: str | None = None
    """P3's concept (plan §1.5), when the title spec carries one."""
    title: str | None = None
    """The published title (in flight: the package's first title)."""
    titles: tuple[str, ...] = ()
    """Every title the package offered (P6's variation fingerprint)."""
    arrangement: tuple[SongArrangement, ...] = ()
    variation: Mapping[str, Any] | None = None
    """P6's upload variation fingerprint (``render_report.variation``)."""
    thumbnail: tuple[str, str] | None = None
    """(uri, checksum) of the first thumbnail: the one P7 uploads."""
    song_sha256s: tuple[str, ...] = ()
    """The songs' WAV SHA-256 (P6's album texture evidence): the key of per-song audio
    features (plan §1.3)."""
    sound_fingerprint: Mapping[str, Any] | None = None
    """Hook for plan §1.3: filled by :func:`load_sound_fingerprints`."""
    results: VideoResults | None = None
    notes: tuple[Mapping[str, Any], ...] = ()
    """The owner's Studio notes about this video (:func:`attach_notes`)."""

    @property
    def uploaded(self) -> bool:
        return self.state == "uploaded"


def recent_values(rows: Iterable[VideoMemory], attribute: str,
                  limit: int | None = None) -> tuple[str, ...]:
    """``attribute`` of the first ``limit`` rows (all when ``None``), newest first,
    skipping rows without one (a row still counts toward ``limit``)."""
    chosen = list(rows) if limit is None else list(rows)[:limit]
    return tuple(str(v) for row in chosen if (v := getattr(row, attribute)))


# -- reading ----------------------------------------------------------------------------


def _connection(source: Connection | Session) -> Connection:
    return source.connection() if isinstance(source, Session) else source


def _has(conn: Connection, schema: str, *tables: str) -> bool:
    inspector = sa.inspect(conn)
    return all(inspector.has_table(table, schema=schema) for table in tables)


def _loads(value: Any) -> Any:
    if isinstance(value, (bytes, str)):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _rows(conn: Connection, sql: str, params: Mapping[str, Any] | None = None,
          *, expanding: Sequence[str] = ()) -> list[dict[str, Any]]:
    statement = sa.text(sql)
    if expanding:
        statement = statement.bindparams(*(sa.bindparam(n, expanding=True) for n in expanding))
    return [dict(r) for r in conn.execute(statement, dict(params or {})).mappings()]


def _text(value: Any) -> str | None:
    return str(value) if isinstance(value, (str, int, float)) and str(value) else None


def _arrangement(track_spec_id: str, spec: Any) -> SongArrangement:
    spec = spec if isinstance(spec, Mapping) else {}
    latitude = spec.get("creative_latitude")
    direction = latitude.get("track_arrangement") if isinstance(latitude, Mapping) else None
    direction = direction if isinstance(direction, Mapping) else {}
    preferences = spec.get("bounded_preferences")
    preferences = preferences if isinstance(preferences, Mapping) else {}
    moods = preferences.get("mood")
    bpm = preferences.get("bpm")
    return SongArrangement(
        track_spec_id=track_spec_id,
        lead=_text(direction.get("lead_instrument")),
        texture=_text(direction.get("texture")),
        energy_shape=_text(direction.get("energy_shape")),
        mood=_text(direction.get("track_mood"))
        or (_text(moods[0]) if isinstance(moods, list) and moods else None),
        scene=_text(direction.get("scene")),
        tempo=int(bpm) if isinstance(bpm, (int, float)) else None,
        key=_text(preferences.get("key_profile")) or _text(direction.get("key_profile")),
    )


@dataclass
class _Facts:
    """What P3 recorded for one experiment."""

    genre: str | None = None
    subgenre: str | None = None
    world: str | None = None
    motion: str | None = None
    thumbnail: str | None = None
    title_type: str | None = None
    concept: str | None = None
    songs: list[SongArrangement] = field(default_factory=list)


def _experiment_facts(conn: Connection, experiment_ids: Sequence[str]) -> dict[str, _Facts]:
    """P3's genome and specs per experiment (the first package's, by spec order)."""
    facts: dict[str, _Facts] = {e: _Facts() for e in experiment_ids}
    if not experiment_ids or not _has(conn, "experiments", "experiments", "content_genomes"):
        return facts
    ids = {"ids": list(experiment_ids)}
    for row in _rows(conn,
                     "select e.experiment_id, g.genre, g.subgenre, g.dimensions_json "
                     "from experiments.experiments e join experiments.content_genomes g "
                     "on g.fingerprint = e.base_genome_fingerprint "
                     "where e.experiment_id in :ids", ids, expanding=("ids",)):
        fact = facts[str(row["experiment_id"])]
        dimensions = _loads(row["dimensions_json"])
        dimensions = dimensions if isinstance(dimensions, Mapping) else {}
        fact.genre, fact.subgenre = _text(row["genre"]), _text(row["subgenre"])
        # Chosen at design, before the specs exist (runs designed but not materialized).
        fact.world = _text(dimensions.get("visual_world"))
        fact.motion = _text(dimensions.get("visual_motion_profile"))
        fact.thumbnail = _text(dimensions.get("thumbnail_family"))
        fact.title_type = _text(dimensions.get("title_archetype"))
    specs = (("visual_specs", "visual_world, motion_profile"),
             ("thumbnail_specs", "thumbnail_family"),
             ("title_specs", "title_archetype, formatting_pattern"))
    for table, columns in specs:
        if not _has(conn, "experiments", table):
            continue
        seen: set[str] = set()
        for row in _rows(conn, f"select experiment_id, {columns} from experiments.{table} "
                         "where experiment_id in :ids order by package_id", ids,
                         expanding=("ids",)):
            experiment = str(row["experiment_id"])
            if experiment in seen:
                continue  # the first package (the control under manual supply)
            seen.add(experiment)
            fact = facts[experiment]
            if table == "visual_specs":
                fact.world = _text(row["visual_world"]) or fact.world
                fact.motion = _text(row["motion_profile"]) or fact.motion
            elif table == "thumbnail_specs":
                fact.thumbnail = _text(row["thumbnail_family"]) or fact.thumbnail
            else:
                fact.title_type = _text(row["title_archetype"]) or fact.title_type
                pattern = _text(row["formatting_pattern"])
                # A pattern with placeholders is the old fixed template, not a concept.
                fact.concept = pattern if pattern and "{" not in pattern else None
    if _has(conn, "experiments", "track_specs"):
        first_package: dict[str, str] = {}
        for row in _rows(conn, "select experiment_id, package_id, track_spec_id, spec_json "
                         "from experiments.track_specs where experiment_id in :ids "
                         "order by package_id, spec_index, track_spec_id", ids,
                         expanding=("ids",)):
            experiment = str(row["experiment_id"])
            if first_package.setdefault(experiment, str(row["package_id"])) != str(
                    row["package_id"]):
                continue
            facts[experiment].songs.append(
                _arrangement(str(row["track_spec_id"]), _loads(row["spec_json"])))
    return facts


def _package_parts(row: Mapping[str, Any]) -> dict[str, Any]:
    report = _loads(row.get("render_report_json"))
    report = report if isinstance(report, Mapping) else {}
    variation = report.get("variation")
    variation = dict(variation) if isinstance(variation, Mapping) else None
    candidates = _loads(row.get("metadata_candidates_json"))
    titles = tuple(str(c["title"]) for c in candidates or []
                   if isinstance(c, Mapping) and c.get("title")) if isinstance(
        candidates, list) else ()
    if variation and isinstance(variation.get("titles"), list):
        titles = tuple(str(t) for t in variation["titles"]) or titles
    thumbnails = _loads(row.get("thumbnails_json"))
    first = thumbnails[0] if isinstance(thumbnails, list) and thumbnails else None
    thumbnail = ((str(first["uri"]), str(first["checksum"]))
                 if isinstance(first, Mapping) and first.get("uri") and first.get("checksum")
                 else None)
    texture = report.get("album_texture")
    evidence = texture.get("evidence") if isinstance(texture, Mapping) else None
    signatures = evidence.get("track_signatures") if isinstance(evidence, Mapping) else None
    shas = tuple(str(s["artifact_sha256"]) for s in signatures or []
                 if isinstance(s, Mapping) and s.get("artifact_sha256")) if isinstance(
        signatures, list) else ()
    return {"variation": variation, "titles": titles, "thumbnail": thumbnail,
            "song_sha256s": shas,
            "world": _text((variation or {}).get("visual_world")),
            "concept": _text((variation or {}).get("playlist_concept"))}


def _results(conn: Connection, video_ids: Sequence[str]) -> dict[str, VideoResults]:
    if not video_ids or not _has(conn, "analytics", "video_metrics"):
        return {}
    best: dict[str, tuple[tuple[bool, datetime], VideoResults]] = {}
    for row in _rows(conn, "select video_id, \"window\", views, "
                     "average_view_duration_seconds, average_percentage_viewed, observed_at "
                     "from analytics.video_metrics where video_id in :ids and status = 'valid'",
                     {"ids": list(video_ids)}, expanding=("ids",)):
        rank = (row["window"] == "lifetime",
                _utc(row["observed_at"]) or datetime.min.replace(tzinfo=UTC))
        found = VideoResults(
            views=None if row["views"] is None else int(row["views"]),
            average_view_duration_seconds=row["average_view_duration_seconds"],
            average_percentage_viewed=row["average_percentage_viewed"])
        video = str(row["video_id"])
        if video not in best or rank > best[video][0]:
            best[video] = (rank, found)
    return {video: found for video, (_, found) in best.items()}


def load_performance(conn: Connection, video_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Plan §1.2: impressions and CTR per video id over every stored reach day
    (``analytics.video_reach_daily``, written by the daily channel report):
    ``{"impressions": int, "click_through_rate": float | None}`` (impression-weighted;
    ``None`` when no day reported a CTR). A video with no stored day is absent."""
    ids = [v for v in dict.fromkeys(video_ids) if v]
    if not ids or not _has(conn, "analytics", "video_reach_daily"):
        return {}
    found = _rows(conn,
                  "select video_id, impressions, ctr_ratio from analytics.video_reach_daily "
                  "where video_id in :ids", {"ids": ids}, expanding=("ids",))
    out: dict[str, dict[str, Any]] = {}
    for row in found:
        entry = out.setdefault(str(row["video_id"]), {"impressions": 0, "_weighted": 0.0,
                                                       "_with_ctr": 0})
        impressions = int(row["impressions"] or 0)
        entry["impressions"] += impressions
        if row["ctr_ratio"] is not None:
            entry["_weighted"] += float(row["ctr_ratio"]) * impressions
            entry["_with_ctr"] += impressions
    for entry in out.values():
        with_ctr = entry.pop("_with_ctr")
        weighted = entry.pop("_weighted")
        entry["click_through_rate"] = weighted / with_ctr if with_ctr else None
    return out


def load_sound_fingerprints(conn: Connection,
                            rows: Sequence[VideoMemory]) -> dict[str, Mapping[str, Any]]:
    """Plan §1.3: a video's sound fingerprint by ``media_package_id``, from
    ``media.song_audio_features`` keyed by :attr:`VideoMemory.song_sha256s` (the newest
    extractor version of each song): ``{"extractor_version", "songs", "measured",
    "mean": {feature: value or vector}, "spread": {scalar feature: std}}``. Only songs
    with stored features count; a video with none is absent."""
    wanted = {sha for row in rows for sha in (row.song_sha256s or ()) if sha}
    if not wanted or not _has(conn, "media", "song_audio_features"):
        return {}
    found = _rows(conn,
                  "select sha256, extractor_version, features_json "
                  "from media.song_audio_features where sha256 in :shas",
                  {"shas": sorted(wanted)}, expanding=("shas",))
    newest: dict[str, tuple[str, Mapping[str, Any]]] = {}
    for stored in found:
        features = _loads(stored["features_json"])
        if isinstance(features, Mapping) and isinstance(features.get("scalars"), Mapping):
            # P6's stored form (``SongAudioFeatures.to_json``): vectors and scalars apart.
            features = {**(features.get("vectors") or {}), **features["scalars"]}
        version = str(stored["extractor_version"])
        if isinstance(features, Mapping) and version >= newest.get(
                str(stored["sha256"]), ("", {}))[0]:
            newest[str(stored["sha256"])] = (version, features)
    out: dict[str, Mapping[str, Any]] = {}
    for video in rows:
        songs = [newest[s] for s in (video.song_sha256s or ()) if s in newest]
        if not video.media_package_id or not songs:
            continue
        out[video.media_package_id] = {
            "extractor_version": max(v for v, _ in songs),
            "songs": len(video.song_sha256s or ()), "measured": len(songs),
            **_mean_and_spread([f for _, f in songs])}
    return out


def _mean_and_spread(songs: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Element-wise mean of every numeric feature (scalar or equal-length vector) the
    songs share, and the standard deviation of the scalar ones."""
    mean: dict[str, Any] = {}
    spread: dict[str, float] = {}
    for key in sorted(set.intersection(*(set(s) for s in songs))):
        values = [s[key] for s in songs]
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            avg = sum(float(v) for v in values) / len(values)
            mean[key] = avg
            spread[key] = (sum((float(v) - avg) ** 2 for v in values) / len(values)) ** 0.5
        elif all(isinstance(v, list) and v and len(v) == len(values[0])
                 and all(isinstance(x, (int, float)) for x in v) for v in values):
            mean[key] = [sum(float(v[i]) for v in values) / len(values)
                         for i in range(len(values[0]))]
    return {"mean": mean, "spread": spread}


def _uploaded(conn: Connection, brand_id: str | None) -> list[VideoMemory]:
    if not _has(conn, "youtube", "publication_records") or not _has(
            conn, "media", "media_packages"):
        return []
    found = _rows(conn,
                  "select p.youtube_video_id, p.media_package_id, p.release_manifest_id, "
                  "p.experiment_id, p.production_directive_id, p.title, p.published_at, "
                  "m.brand_id, m.render_report_json, m.metadata_candidates_json, "
                  "m.thumbnails_json from youtube.publication_records p "
                  "join media.media_packages m on m.media_package_id = p.media_package_id "
                  + ("where m.brand_id = :brand " if brand_id is not None else ""),
                  {"brand": brand_id})
    found.sort(key=lambda r: (_utc(r["published_at"]), str(r["youtube_video_id"])),
               reverse=True)
    latest: dict[str, dict[str, Any]] = {}
    for row in found:  # a re-upload of the same package: the newest one counts
        latest.setdefault(str(row["media_package_id"]), row)
    rows = list(latest.values())
    facts = _experiment_facts(conn, sorted({str(r["experiment_id"]) for r in rows}))
    runs = _runs_by_directive(conn, [str(r["production_directive_id"]) for r in rows])
    results = _results(conn, [str(r["youtube_video_id"]) for r in rows])
    memory: list[VideoMemory] = []
    for row in rows:
        fact = facts.get(str(row["experiment_id"])) or _Facts()
        parts = _package_parts(row)
        title = _text(row["title"]) or (parts["titles"][0] if parts["titles"] else None)
        variation = parts["variation"]
        if variation is not None and title:
            variation = {**variation, "published_title": title}
        memory.append(VideoMemory(
            state="uploaded", brand_id=str(row["brand_id"]),
            at=_utc(row["published_at"]) or datetime.min.replace(tzinfo=UTC),
            experiment_id=str(row["experiment_id"]),
            directive_id=str(row["production_directive_id"]),
            workflow_id=runs.get(str(row["production_directive_id"])),
            media_package_id=str(row["media_package_id"]),
            release_manifest_id=str(row["release_manifest_id"]),
            youtube_video_id=str(row["youtube_video_id"]),
            genre=fact.genre, subgenre=fact.subgenre,
            # P6's world is the one the picture shows (a session compilation's included).
            visual_world=parts["world"] or fact.world, motion_profile=fact.motion,
            thumbnail_style=fact.thumbnail, title_type=fact.title_type,
            concept=parts["concept"] or fact.concept, title=title, titles=parts["titles"],
            arrangement=tuple(fact.songs), variation=variation, thumbnail=parts["thumbnail"],
            song_sha256s=parts["song_sha256s"],
            results=results.get(str(row["youtube_video_id"])) or VideoResults()))
    return memory


def _runs_by_directive(conn: Connection, directive_ids: Sequence[str]) -> dict[str, str]:
    if not directive_ids or not _has(conn, "ops", "pipeline_runs"):
        return {}
    return {str(r["directive_id"]): str(r["workflow_id"]) for r in _rows(
        conn, "select directive_id, workflow_id from ops.pipeline_runs "
        "where directive_id in :ids order by created_at", {"ids": list(directive_ids)},
        expanding=("ids",))}


def _directive_subgenres(conn: Connection, directive_ids: Sequence[str]) -> dict[str, str]:
    """The sub-style P2's brief named (a run P3 has not designed yet)."""
    if not directive_ids or not _has(conn, "ar", "ar_production_directive"):
        return {}
    kind = sa.Uuid(as_uuid=False)  # P2's id column: dashless hex on SQLite, uuid on PG
    statement = sa.text("select id, brief_json from ar.ar_production_directive "
                        "where id in :ids").bindparams(
        sa.bindparam("ids", expanding=True, type_=kind)).columns(
        sa.column("id", kind), sa.column("brief_json", sa.JSON))
    wanted = []
    for directive in directive_ids:
        try:
            wanted.append(str(uuid.UUID(directive)))
        except ValueError:
            continue  # not a P2 directive id (a hand-made run)
    if not wanted:
        return {}
    found: dict[str, str] = {}
    for row in conn.execute(statement, {"ids": wanted}).mappings():
        brief = _loads(row["brief_json"])
        subgenre = brief.get("subgenre") if isinstance(brief, Mapping) else None
        if subgenre:
            found[str(row["id"])] = str(subgenre)
    return found


def _in_flight(conn: Connection, brand_id: str | None,
               uploaded_experiments: set[str]) -> list[VideoMemory]:
    if not _has(conn, "ops", "pipeline_runs"):
        return []
    runs = _rows(conn,
                 "select workflow_id, directive_id, brand_id, state, created_at "
                 "from ops.pipeline_runs where state not in :terminal "
                 "and workflow_id not like :test"
                 + (" and brand_id = :brand" if brand_id is not None else ""),
                 {"terminal": list(TERMINAL_RUN_STATES), "test": f"{TEST_RUN_PREFIX}%",
                  "brand": brand_id}, expanding=("terminal",))
    runs.sort(key=lambda r: (_utc(r["created_at"]), str(r["workflow_id"])), reverse=True)
    directives = [str(r["directive_id"]) for r in runs]
    experiments: dict[str, str] = {}
    if directives and _has(conn, "experiments", "experiments"):
        for row in _rows(conn, "select production_directive_id, experiment_id "
                         "from experiments.experiments where production_directive_id in :ids "
                         "order by created_at, experiment_id", {"ids": directives},
                         expanding=("ids",)):
            experiments[str(row["production_directive_id"])] = str(row["experiment_id"])
    if experiments and _has(conn, "youtube", "publication_records"):
        uploaded_experiments = uploaded_experiments | {str(r["experiment_id"]) for r in _rows(
            conn, "select experiment_id from youtube.publication_records "
            "where experiment_id in :ids", {"ids": sorted(set(experiments.values()))},
            expanding=("ids",))}
    facts = _experiment_facts(conn, sorted(set(experiments.values())))
    briefs = _directive_subgenres(conn, directives)
    packages: dict[str, dict[str, Any]] = {}
    if experiments and _has(conn, "media", "media_packages"):
        for row in _rows(conn, "select media_package_id, release_manifest_id, experiment_id, "
                         "render_report_json, metadata_candidates_json, thumbnails_json, "
                         "created_at from media.media_packages where experiment_id in :ids "
                         "and status in ('ready_for_publish', 'awaiting_thumbnail_art', "
                         "'published')", {"ids": sorted(set(experiments.values()))},
                         expanding=("ids",)):
            held = packages.get(str(row["experiment_id"]))
            if held is None or (_utc(row["created_at"]), str(row["media_package_id"])) > (
                    _utc(held["created_at"]), str(held["media_package_id"])):
                packages[str(row["experiment_id"])] = row  # the newest package
    memory: list[VideoMemory] = []
    for run in runs:
        experiment = experiments.get(str(run["directive_id"]))
        if experiment in uploaded_experiments:
            continue
        fact = (facts.get(experiment) if experiment else None) or _Facts()
        package = packages.get(experiment or "")
        parts = _package_parts(package) if package is not None else {}
        titles = parts.get("titles") or ()
        memory.append(VideoMemory(
            state="in_flight", brand_id=str(run["brand_id"]),
            at=_utc(run["created_at"]) or datetime.min.replace(tzinfo=UTC),
            experiment_id=experiment, directive_id=str(run["directive_id"]),
            workflow_id=str(run["workflow_id"]),
            media_package_id=None if package is None else str(package["media_package_id"]),
            release_manifest_id=(None if package is None
                                 else str(package["release_manifest_id"])),
            genre=fact.genre,
            subgenre=fact.subgenre or briefs.get(str(run["directive_id"])),
            visual_world=parts.get("world") or fact.world, motion_profile=fact.motion,
            thumbnail_style=fact.thumbnail, title_type=fact.title_type,
            concept=parts.get("concept") or fact.concept,
            title=titles[0] if titles else None, titles=titles,
            arrangement=tuple(fact.songs), variation=parts.get("variation"),
            thumbnail=parts.get("thumbnail"), song_sha256s=parts.get("song_sha256s") or ()))
    return memory


def load_channel_memory(source: Connection | Session, *, brand_id: str | None,
                        as_of: datetime | None = None, include_in_flight: bool = True,
                        genre: str | None = None) -> tuple[VideoMemory, ...]:
    """The brand's videos, newest first: runs in flight, then uploads (module docstring).

    ``brand_id=None`` reads every brand (a caller that cannot know it). ``as_of`` leaves
    out what happened after it (a replay, or a test against a shared database with a
    fixed clock). ``genre`` keeps only the videos P3 designed in that genre (and the ones
    it did not design, e.g. a session compilation)."""
    conn = _connection(source)
    uploaded = _uploaded(conn, brand_id)
    flying = (_in_flight(conn, brand_id, {r.experiment_id for r in uploaded if r.experiment_id})
              if include_in_flight else [])
    rows = [r for r in (*flying, *uploaded)
            if (as_of is None or r.at <= as_of) and (genre is None or r.genre in (None, genre))]
    performance = load_performance(conn, [r.youtube_video_id for r in rows if r.youtube_video_id])
    sound = load_sound_fingerprints(conn, rows)
    out: list[VideoMemory] = []
    for row in rows:
        extra = performance.get(row.youtube_video_id or "")
        if extra and row.results is not None:
            row = replace(row, results=replace(
                row.results, impressions=extra.get("impressions"),
                click_through_rate=extra.get("click_through_rate")))
        if row.media_package_id and row.media_package_id in sound:
            row = replace(row, sound_fingerprint=sound[row.media_package_id])
        out.append(row)
    return tuple(out)


def attach_notes(rows: Sequence[VideoMemory],
                 notes: Iterable[Mapping[str, Any]]) -> tuple[VideoMemory, ...]:
    """The rows with the owner's Studio notes (``data/studio-notes.json``) that name their
    run or package."""
    listed = list(notes)
    out = []
    for row in rows:
        keys = {k for k in (row.workflow_id, row.media_package_id) if k}
        found = tuple(n for n in listed  # in the file's order
                      if keys & {str(n.get("workflow_id")), str(n.get("media_package_id"))})
        out.append(replace(row, notes=found) if found else row)
    return tuple(out)


def brand_for_directive(source: Connection | Session, directive_id: str) -> str | None:
    """The brand of the run made for a P2 directive (``None``: no run is known)."""
    conn = _connection(source)
    if not _has(conn, "ops", "pipeline_runs"):
        return None
    found = _rows(conn, "select brand_id from ops.pipeline_runs where directive_id = :d "
                  "order by created_at", {"d": directive_id})
    return str(found[0]["brand_id"]) if found else None


# -- thumbnails -------------------------------------------------------------------------


def image_dhash(data: bytes, *, size: int = 8) -> int:
    """A 64-bit difference hash of an image: grey, ``size+1`` by ``size``, one bit per
    horizontally neighbouring pair (brighter left). Close pictures differ in few bits."""
    from PIL import Image

    with Image.open(BytesIO(data)) as image:
        grey = image.convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
        pixels = grey.tobytes()
    bits = 0
    for row in range(size):
        for column in range(size):
            left = pixels[row * (size + 1) + column]
            right = pixels[row * (size + 1) + column + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return bits


def hash_distance(a: int, b: int) -> int:
    """How many bits two :func:`image_dhash` values differ in (0: the same picture)."""
    return (a ^ b).bit_count()
