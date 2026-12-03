"""Genome Engine: normalization, data-driven templates and creative latitude (P3 §6–§9, §25, §67–§69).

Templates are versioned configuration, not code (§67): they live in
``genome/templates/genome_templates.json``, keyed by genre, and are validated when loaded.
A genre without a template is refused with ``unknown_genre``; it never borrows another
genre's template. Each template also carries the genre's ontology for experimentable
categorical dimensions (``alternatives``), which the treatment generator draws from.

The same file declares ``playlist_duration_buckets``: the playlist-length range each P2
``duration_bucket`` stands for, and ``playlist_duration_policy``: the owner's playlist
length (decision 2026-10-15, ADR-0036, amended 2026-11-01 by ADR-0044: 20–30 minutes,
the ``20_30m`` bucket; the target is only the planning midpoint). The policy is the single
source of a playlist range:

* a brief that names a bucket gets that bucket's range, which must lie inside the
  policy (``playlist_duration_outside_policy`` otherwise, never clamped);
* a brief that names none gets the policy range itself (P1's arms carry no duration
  bucket unless a title names one, so P2's directives often name none);
* a bucket the table does not declare is refused (``playlist_duration_bucket_unknown``),
  never mapped to a nearby one;
* every genre template's ``playlist_duration`` must lie inside the policy, or the
  library refuses to load (R5: lofi and jazz templates declared 60–120 min, ambient
  60–180, and an open brief inherited them).

``subgenre_templates`` maps a genre's sub-styles to their own (child) templates (ADR-0044
amendment, decision 1): a brief whose ``subgenre`` is listed gets that template; one with
no subgenre, or an unlisted one, gets a sub-style P3 picks: one not among the genre's most
recent videos, so consecutive videos differ (ADR-0044, revised 2026-11-01). A template may declare
``bpm_limits``, the tempo every treatment of it must stay inside (ADR-0044 decision 2:
70–110 BPM for focus music); its own ``bpm`` must lie inside them, or it fails to load.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from plm_contracts import AllocationType
from plm_platform.channel_performance import ChannelPerformance, thompson_pick
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..domain.enums import EnergyLevel, VocalGender, VocalMode
from ..domain.errors import GenomeBuildError
from ..domain.genome import CANONICAL_DIMENSIONS, BpmRange, ContentGenome, DurationRange

if TYPE_CHECKING:
    from ..ingestion.p2_adapter import AdaptedDirective

__all__ = [
    "ALTERNATIVE_DIMENSIONS",
    "PLAYLIST_DURATION_BUCKET_UNKNOWN",
    "PLAYLIST_DURATION_OUTSIDE_POLICY",
    "ROTATED_PACKAGING",
    "TEMPLATES_PATH",
    "CreativeLatitudeEnvelope",
    "GenomeEngine",
    "GenreTemplate",
    "SubgenrePerformance",
    "TemplateLibrary",
    "TemplateLibraryError",
    "TemplateNotFoundError",
    "UnknownGenreError",
    "brief_genre",
    "brief_playlist_duration",
    "brief_subgenre_note",
    "brief_template",
    "build_genome_from_directive",
    "default_template_library",
    "normalize_dimension_value",
]

TEMPLATES_PATH: Final[Path] = Path(__file__).resolve().parent / "templates" / "genome_templates.json"

ALIAS_MAP: Mapping[str, str] = {
    "r&b": "rnb",
    "r_and_b": "rnb",
    "hip-hop": "hip_hop",
    "hip hop": "hip_hop",
    "lo-fi": "lofi",
    "lo fi": "lofi",
    # P1 names a house subgenre; P3's house template is the deep-house one.
    "deep_house": "house",
    "deep house": "house",
}

ALTERNATIVE_DIMENSIONS: Final[frozenset[str]] = frozenset(
    {
        "visual_world",
        "visual_motion_profile",
        "thumbnail_family",
        "title_archetype",
        "hook_profile",
        "song_structure",
        "production_style",
        "lyric_density",
        "key_profile",
    }
)
"""Categorical dimensions a template may give an ontology of alternatives for."""

_TEMPLATE_META_KEYS: Final[frozenset[str]] = frozenset(
    {"parent", "alternatives", "bpm_limits", "energy_limits", "mood_limits"})

PLAYLIST_DURATION_BUCKET_UNKNOWN: Final[str] = "playlist_duration_bucket_unknown"
PLAYLIST_DURATION_OUTSIDE_POLICY: Final[str] = "playlist_duration_outside_policy"

OWNER_MINUTES_BUCKET: Final[re.Pattern[str]] = re.compile(r"(\d{1,3})m")
"""The owner's typed length (owner 2026-11-23: "95m" is 95 minutes), besides the table's
named buckets."""
OWNER_MINUTES_SLACK_SECONDS: Final[int] = 300
"""How far either side of the owner's minutes a video may land: songs run about 3.5
minutes, so P6 needs a window wider than one song to fit whole songs."""


def normalize_dimension_value(dimension: str, value: str) -> str:
    """Normalize dimension string values to canonical lowercase snake_case tokens."""
    cleaned = value.strip().lower()
    cleaned = ALIAS_MAP.get(cleaned, cleaned)
    cleaned = re.sub(r"[\s\-]+", "_", cleaned)
    cleaned = re.sub(r"[^\w_]", "", cleaned)
    return cleaned.strip("_")


class TemplateLibraryError(ValueError):
    """The template data file is malformed. Raised at load time, never at use time."""


class TemplateNotFoundError(GenomeBuildError):
    """A referenced genome template does not exist."""

    def __init__(self, name: str) -> None:
        super().__init__(
            "template_not_found", f"Genome template '{name}' not found", field_paths=[name]
        )


class UnknownGenreError(GenomeBuildError):
    """No template is declared for the genre; another genre's template is never used."""

    def __init__(self, genre: str, known: tuple[str, ...]) -> None:
        super().__init__(
            "unknown_genre",
            f"No genome template for genre {genre!r}; known genres: {', '.join(known)}",
            field_paths=["brief.genre"],
        )


def choose_fresh(listed: tuple[str, ...], seed: str, recent: tuple[str, ...]) -> str:
    """One of ``listed`` (non-empty) absent from ``recent`` (newest first); when every one
    appears, the one used longest ago. A stable hash of ``seed`` picks among the fresh."""
    unused = tuple(item for item in listed if item not in recent)
    if not unused:
        return max(listed, key=recent.index)
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return unused[int.from_bytes(digest[:4], "big") % len(unused)]


@dataclass(frozen=True, slots=True)
class SubgenrePerformance:
    """The channel's results per sub-style and how many latest videos count as recent."""

    scores: ChannelPerformance
    window: int = 3


class GenreTemplate(BaseModel):
    """A resolved, validated template: the default genome and the genre's ontology."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    template_name: str
    genome: ContentGenome
    alternatives: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    bpm_limits: BpmRange | None = None
    """The tempo bounds every treatment keeps (none: only the generator's own bounds)."""
    energy_limits: tuple[EnergyLevel, ...] | None = None
    """The energy levels every treatment keeps (none: the whole ladder)."""
    mood_limits: tuple[str, ...] | None = None
    """The moods a brief may set (review #43: P1's sensual or romantic never reaches a
    focus genome); none: any mood."""


class TemplateLibrary:
    """Validated genome templates keyed by name, and the genre → template mapping."""

    def __init__(self, raw: Mapping[str, Any]) -> None:
        try:
            self.version = str(raw["templates_version"])
            self._templates: dict[str, dict[str, Any]] = {
                str(k): dict(v) for k, v in raw["templates"].items()
            }
            self._genres: dict[str, str] = {
                str(k): str(v) for k, v in raw["genre_templates"].items()
            }
        except (KeyError, AttributeError, TypeError) as exc:
            raise TemplateLibraryError(f"template library is missing a section: {exc}") from exc
        if not self.version:
            raise TemplateLibraryError("templates_version must be non-empty")
        self._inference = self._parse_inference(raw.get("brief_genre_inference"))
        self._buckets = self._parse_buckets(raw.get("playlist_duration_buckets", {}))
        self._policy = self._parse_policy(raw.get("playlist_duration_policy"))
        self._allowed = self._parse_allowed(raw.get("playlist_duration_policy"))
        self._resolved: dict[str, GenreTemplate] = {}
        for name in sorted(self._templates):
            self._resolved[name] = self._build(name)
            declared = self._resolved[name].genome.playlist_duration
            if not self._inside_policy(declared):
                raise TemplateLibraryError(
                    f"{PLAYLIST_DURATION_OUTSIDE_POLICY}: template {name!r} declares a "
                    f"{declared.min_seconds}-{declared.max_seconds} s playlist, outside the "
                    f"policy range {self._policy.min_seconds}-{self._policy.max_seconds} s"
                )
        for genre, name in sorted(self._genres.items()):
            if normalize_dimension_value("genre", genre) != genre:
                raise TemplateLibraryError(f"genre key {genre!r} is not a normalized token")
            if name not in self._resolved:
                raise TemplateLibraryError(f"genre {genre!r} maps to missing template {name!r}")
            if self._resolved[name].genome.genre != genre:
                raise TemplateLibraryError(
                    f"genre {genre!r} maps to template {name!r} of genre "
                    f"{self._resolved[name].genome.genre!r}"
                )

        self._subgenres = self._parse_subgenres(raw.get("subgenre_templates"))

        for genres in [*self._inference.values()]:
            unknown = [genre for genre in genres if genre not in self._genres]
            if unknown:
                raise TemplateLibraryError(f"brief_genre_inference names unknown genres {unknown}")

    def _parse_subgenres(self, raw: Any) -> dict[str, dict[str, str]]:
        """``{genre: {subgenre: template}}``; absent means no genre has sub-style templates."""
        if raw is None:
            return {}
        try:
            table = {str(genre): {str(sub): str(name) for sub, name in subs.items()}
                     for genre, subs in raw["by_genre"].items()}
        except (KeyError, AttributeError, TypeError) as exc:
            raise TemplateLibraryError(f"subgenre_templates is malformed: {exc}") from exc
        for genre, subs in sorted(table.items()):
            if genre not in self._genres:
                raise TemplateLibraryError(
                    f"subgenre_templates names genre {genre!r}, which has no template")
            for sub, name in sorted(subs.items()):
                if normalize_dimension_value("subgenre", sub) != sub:
                    raise TemplateLibraryError(f"subgenre key {sub!r} is not a normalized token")
                if name not in self._resolved:
                    raise TemplateLibraryError(
                        f"subgenre {genre}/{sub} maps to missing template {name!r}")
                genome = self._resolved[name].genome
                if (genome.genre, genome.subgenre) != (genre, sub):
                    raise TemplateLibraryError(
                        f"subgenre {genre}/{sub} maps to template {name!r} of "
                        f"{genome.genre}/{genome.subgenre}")
        return table

    @staticmethod
    def _parse_inference(raw: Any) -> dict[str, tuple[str, ...]]:
        """``{use_case: genres}`` plus ``""`` for an open brief; absent means no inference."""
        if raw is None:
            return {}
        try:
            table = {str(k): tuple(str(g) for g in v) for k, v in raw["by_use_case"].items()}
            table[""] = tuple(str(g) for g in raw["open_brief"])
        except (KeyError, AttributeError, TypeError) as exc:
            raise TemplateLibraryError(f"brief_genre_inference is malformed: {exc}") from exc
        if any(not genres for genres in table.values()):
            raise TemplateLibraryError("brief_genre_inference lists an empty genre set")
        return table

    def infer_genre(self, use_cases: tuple[str, ...], directive_id: str) -> tuple[str, str]:
        """A genre for a brief that names none, and the note that records why.

        The first use case with an entry decides the candidates (none: the open list); a
        stable hash of the directive id picks one, so repeated arms spread across genres.
        """
        use_case = next((u for u in use_cases if u in self._inference), "")
        candidates = self._inference.get(use_case)
        if candidates is None:
            raise GenomeBuildError(
                "genre_unspecified",
                "The directive brief names no genre and the templates declare no inference",
                field_paths=["brief.genre"],
            )
        digest = hashlib.sha256(directive_id.encode("utf-8")).digest()
        genre = candidates[int.from_bytes(digest[:4], "big") % len(candidates)]
        return genre, f"genre_inferred:{genre}:use_case={use_case or 'none'}"

    @classmethod
    def from_file(cls, path: Path) -> TemplateLibrary:
        with path.open(encoding="utf-8") as handle:
            return cls(json.load(handle))

    @property
    def genres(self) -> tuple[str, ...]:
        return tuple(sorted(self._genres))

    @property
    def playlist_duration_buckets(self) -> tuple[str, ...]:
        return tuple(sorted(self._buckets))

    @property
    def playlist_duration_policy(self) -> DurationRange:
        """The owner's playlist range (ADR-0036): what an open brief gets."""
        return self._policy

    def playlist_duration_for_bucket(self, bucket: str) -> DurationRange:
        """The declared playlist range of a P2 ``duration_bucket``; an unknown bucket or
        one outside the policy range is refused, never mapped or clamped. ``"95m"`` is the
        owner's typed minutes: 95 min, 5 min either side, kept inside the policy."""
        minutes = OWNER_MINUTES_BUCKET.fullmatch(bucket)
        if minutes is not None:
            return self._owner_minutes(bucket, int(minutes.group(1)) * 60)
        found = self._buckets.get(bucket)
        if found is None:
            raise GenomeBuildError(
                PLAYLIST_DURATION_BUCKET_UNKNOWN,
                f"duration_bucket {bucket!r} declares no playlist range; declared buckets: "
                f"{', '.join(sorted(self._buckets)) or 'none'}",
                field_paths=["brief.duration_bucket"],
            )
        if not self._inside_policy(found):
            raise GenomeBuildError(
                PLAYLIST_DURATION_OUTSIDE_POLICY,
                f"duration_bucket {bucket!r} ({found.min_seconds}-{found.max_seconds} s) lies "
                f"outside the playlist policy {self._allowed.min_seconds}-"
                f"{self._allowed.max_seconds} s (ADR-0036)",
                field_paths=["brief.duration_bucket"],
            )
        return found

    def playlist_duration_or_policy(self, bucket: str) -> tuple[DurationRange, str | None]:
        """The bucket's range, or the policy range with a note when the bucket is unknown or
        lies outside the policy (owner decision 2026-10-31, amending ADR-0036: such an arm
        is produced at the policy length, not refused)."""
        try:
            return self.playlist_duration_for_bucket(bucket), None
        except GenomeBuildError as exc:
            if exc.code not in (PLAYLIST_DURATION_BUCKET_UNKNOWN,
                                PLAYLIST_DURATION_OUTSIDE_POLICY):
                raise
            return self._policy, f"duration_bucket_mapped:{bucket}->policy"

    def _owner_minutes(self, bucket: str, target: int) -> DurationRange:
        allowed = self._allowed
        if not allowed.min_seconds <= target <= allowed.max_seconds:
            raise GenomeBuildError(
                PLAYLIST_DURATION_OUTSIDE_POLICY,
                f"duration_bucket {bucket!r} ({target} s) lies outside the playlist policy "
                f"{allowed.min_seconds}-{allowed.max_seconds} s",
                field_paths=["brief.duration_bucket"],
            )
        return DurationRange(
            min_seconds=max(allowed.min_seconds, target - OWNER_MINUTES_SLACK_SECONDS),
            max_seconds=min(allowed.max_seconds, target + OWNER_MINUTES_SLACK_SECONDS),
            target_seconds=target)

    def _inside_policy(self, declared: DurationRange) -> bool:
        return (self._allowed.min_seconds <= declared.min_seconds
                and declared.max_seconds <= self._allowed.max_seconds)

    def _parse_allowed(self, raw: Any) -> DurationRange:
        """The lengths a named bucket may have (``allowed_range``, owner 2026-11-10: the
        owner picks the length at Start); without it, only the default bucket's range."""
        allowed = raw.get("allowed_range") if isinstance(raw, Mapping) else None
        if allowed is None:
            return self._policy
        try:
            found = DurationRange.model_validate(allowed)
        except ValueError as exc:
            raise TemplateLibraryError(f"playlist_duration_policy.allowed_range: {exc}") from exc
        if not (found.min_seconds <= self._policy.min_seconds
                and self._policy.max_seconds <= found.max_seconds):
            raise TemplateLibraryError(
                "playlist_duration_policy.allowed_range must contain the default bucket")
        return found

    def _parse_policy(self, raw: Any) -> DurationRange:
        if not isinstance(raw, Mapping) or not isinstance(raw.get("default_bucket"), str):
            raise TemplateLibraryError(
                "playlist_duration_policy with a default_bucket is required (ADR-0036); "
                "nothing defaults a playlist length")
        bucket = str(raw["default_bucket"])
        if bucket not in self._buckets:
            raise TemplateLibraryError(
                f"playlist_duration_policy names undeclared bucket {bucket!r}")
        return self._buckets[bucket]

    @staticmethod
    def _parse_buckets(raw: Any) -> dict[str, DurationRange]:
        if not isinstance(raw, Mapping):
            raise TemplateLibraryError("playlist_duration_buckets must be an object")
        buckets: dict[str, DurationRange] = {}
        for name, value in sorted(raw.items()):
            try:
                declared = DurationRange.model_validate(value)
            except ValidationError as exc:
                raise TemplateLibraryError(
                    f"playlist duration bucket {name!r} is not a valid range: {exc}"
                ) from exc
            midpoint = round((declared.min_seconds + declared.max_seconds) / 2)
            if declared.target_seconds != midpoint:
                raise TemplateLibraryError(
                    f"playlist duration bucket {name!r} must declare its midpoint "
                    f"{midpoint} as target_seconds (the target is only a planning midpoint)"
                )
            buckets[str(name)] = declared
        return buckets

    def resolve(self, name: str, _chain: tuple[str, ...] = ()) -> dict[str, Any]:
        """Merge a template over its parents; a child wins only where it sets a value (§68)."""
        if name not in self._templates:
            raise TemplateNotFoundError(name)
        if name in _chain:
            raise TemplateLibraryError(f"template inheritance cycle: {' -> '.join((*_chain, name))}")
        template = dict(self._templates[name])
        parent_name = template.pop("parent", None)
        if parent_name is None:
            return template
        merged = self.resolve(str(parent_name), (*_chain, name))
        alternatives = dict(merged.get("alternatives", {}))
        alternatives.update(template.pop("alternatives", {}))
        merged.update(template)
        if alternatives:
            merged["alternatives"] = alternatives
        return merged

    def template(self, name: str) -> GenreTemplate:
        if name not in self._resolved:
            raise TemplateNotFoundError(name)
        return self._resolved[name]

    def for_genre(self, genre: str) -> GenreTemplate:
        name = self._genres.get(genre)
        if name is None:
            raise UnknownGenreError(genre, self.genres)
        return self._resolved[name]

    def subgenres(self, genre: str) -> tuple[str, ...]:
        """The sub-styles with their own template under ``genre``."""
        return tuple(sorted(self._subgenres.get(genre, {})))

    def choose_subgenre(self, genre: str, directive_id: str,
                        recent: tuple[str, ...] = (),
                        performance: SubgenrePerformance | None = None) -> str | None:
        """A sub-style for a brief that names none (or an unlisted one); ``None`` when
        ``genre`` lists no sub-styles.

        ``recent`` is the genre's sub-styles, newest video first. Without ``performance``
        (or before any video is measured): a sub-style absent from it is preferred; when
        every one appears, the one used longest ago is taken. A stable hash of the
        directive id picks among the equally fresh ones.

        With ``performance`` (owner 2026-12-04: pick on what performs): the sub-styles
        outside the last ``performance.window`` videos (a ``double_down`` one stays in)
        compete by a Thompson draw on their YouTube results, seeded by the directive id
        (:func:`plm_platform.channel_performance.thompson_pick`).
        """
        listed = self.subgenres(genre)
        if not listed:
            return None
        if performance is not None and performance.scores.measured_videos:
            blocked = set(recent[:performance.window]) - performance.scores.double_down
            fresh = [s for s in listed if s not in blocked]
            if fresh:
                return thompson_pick(performance.scores, fresh,
                                     random.Random(f"p3-subgenre:{directive_id}"))
        return choose_fresh(listed, directive_id, recent)

    def for_subgenre(self, genre: str, subgenre: str | None) -> GenreTemplate:
        """The sub-style's template when ``genre`` lists it, else the genre's template."""
        name = self._subgenres.get(genre, {}).get(subgenre or "")
        return self._resolved[name] if name is not None else self.for_genre(genre)

    def _build(self, name: str) -> GenreTemplate:
        unknown = set(self._templates[name]) - set(CANONICAL_DIMENSIONS) - _TEMPLATE_META_KEYS
        if unknown:
            raise TemplateLibraryError(f"template {name!r} has unknown keys {sorted(unknown)}")
        resolved = self.resolve(name)
        missing = [d for d in CANONICAL_DIMENSIONS if d not in resolved]
        if missing:
            raise TemplateLibraryError(f"template {name!r} does not declare {missing}")
        try:
            genome = ContentGenome.model_validate({d: resolved[d] for d in CANONICAL_DIMENSIONS})
        except ValidationError as exc:
            raise TemplateLibraryError(f"template {name!r} is not a valid genome: {exc}") from exc
        bpm_limits: BpmRange | None = None
        if "bpm_limits" in resolved:
            try:
                bpm_limits = BpmRange.model_validate(resolved["bpm_limits"])
            except ValidationError as exc:
                raise TemplateLibraryError(
                    f"template {name!r} bpm_limits is not a valid range: {exc}") from exc
            if not (bpm_limits.min_bpm <= genome.bpm.min_bpm
                    and genome.bpm.max_bpm <= bpm_limits.max_bpm):
                raise TemplateLibraryError(
                    f"template {name!r} declares bpm {genome.bpm.min_bpm}-"
                    f"{genome.bpm.max_bpm}, outside its bpm_limits {bpm_limits.min_bpm}-"
                    f"{bpm_limits.max_bpm}")
        energy_limits: tuple[EnergyLevel, ...] | None = None
        if "energy_limits" in resolved:
            try:
                energy_limits = tuple(EnergyLevel(v) for v in resolved["energy_limits"])
            except ValueError as exc:
                raise TemplateLibraryError(
                    f"template {name!r} energy_limits names an unknown level: {exc}") from exc
            if genome.energy not in energy_limits:
                raise TemplateLibraryError(
                    f"template {name!r} declares energy {genome.energy.value}, outside its "
                    f"energy_limits {[level.value for level in energy_limits]}")
        mood_limits: tuple[str, ...] | None = None
        if "mood_limits" in resolved:
            mood_limits = tuple(str(v) for v in resolved["mood_limits"])
            if not mood_limits or any(normalize_dimension_value("mood", m) != m
                                      for m in mood_limits):
                raise TemplateLibraryError(
                    f"template {name!r} mood_limits must be non-empty normalized tokens")
            outside = [m for m in genome.mood if m not in mood_limits]
            if outside:
                raise TemplateLibraryError(
                    f"template {name!r} declares mood {outside}, outside its mood_limits "
                    f"{list(mood_limits)}")
        alternatives: dict[str, tuple[str, ...]] = {}
        for dim, values in dict(resolved.get("alternatives", {})).items():
            if dim not in ALTERNATIVE_DIMENSIONS:
                raise TemplateLibraryError(
                    f"template {name!r} declares alternatives for {dim!r}, which is not an "
                    "alternative-bearing dimension"
                )
            tokens = tuple(str(v) for v in values)
            if not tokens or any(normalize_dimension_value(dim, t) != t for t in tokens):
                raise TemplateLibraryError(
                    f"template {name!r} alternatives for {dim!r} must be non-empty normalized tokens"
                )
            if len(set(tokens)) != len(tokens):
                raise TemplateLibraryError(f"template {name!r} repeats an alternative for {dim!r}")
            alternatives[dim] = tokens
        return GenreTemplate(template_name=name, genome=genome, alternatives=alternatives,
                             bpm_limits=bpm_limits, energy_limits=energy_limits,
                             mood_limits=mood_limits)


@lru_cache(maxsize=1)
def default_template_library() -> TemplateLibrary:
    """The shipped template library, loaded and validated once per process."""
    return TemplateLibrary.from_file(TEMPLATES_PATH)


class GenomeEngine:
    """Manages genome templates, inheritance, and normalization (§67–§69)."""

    def __init__(self, library: TemplateLibrary | None = None) -> None:
        self.library = library or default_template_library()

    def get_template(self, name: str) -> dict[str, Any]:
        """Resolve a template, merging parent overrides if present."""
        return self.library.resolve(name)

    def template_for_genre(self, genre: str) -> GenreTemplate:
        return self.library.for_genre(genre)


PACKAGING_VARIABLES: Final[tuple[str, ...]] = (
    "title_archetype",
    "thumbnail_family",
    "visual_motion_profile",
)


class CreativeLatitudeEnvelope(BaseModel):
    """Bounds on permissible creative variation for one exploration level (§25).

    ``experimentable_variables`` is the set of genome dimensions an experiment at this
    level may vary; values for categorical ones come from the genre's ontology.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    exploration_level: AllocationType
    bpm_variance_pct: float = Field(ge=0.0, le=0.5)
    energy_steps: int = Field(ge=0, le=4)
    experimentable_variables: tuple[str, ...]
    allowed_vocal_modes: tuple[VocalMode, ...] = (VocalMode.VOCAL, VocalMode.INSTRUMENTAL)

    def permits(self, variable: str) -> bool:
        return variable in self.experimentable_variables

    @classmethod
    def default_for_exploration(cls, level: str) -> CreativeLatitudeEnvelope:
        allocation = AllocationType(level)
        if allocation is AllocationType.RADICAL_EXPLORE:
            return cls(
                exploration_level=allocation,
                bpm_variance_pct=0.15,
                energy_steps=2,
                experimentable_variables=(
                    "bpm",
                    "energy",
                    *PACKAGING_VARIABLES,
                    "visual_world",
                    "hook_profile",
                    "production_style",
                    "song_structure",
                    "lyric_density",
                ),
            )
        if allocation is AllocationType.ADJACENT_EXPLORE:
            return cls(
                exploration_level=allocation,
                bpm_variance_pct=0.10,
                energy_steps=1,
                experimentable_variables=(
                    "bpm",
                    "energy",
                    *PACKAGING_VARIABLES,
                    "visual_world",
                    "hook_profile",
                    "production_style",
                ),
            )
        return cls(
            exploration_level=allocation,
            bpm_variance_pct=0.05,
            energy_steps=1,
            experimentable_variables=("bpm", "energy", *PACKAGING_VARIABLES),
        )


def _present(value: Any) -> bool:
    return value not in (None, "", [], ())


def _token_tuple(dimension: str, value: Any) -> tuple[str, ...]:
    items = value if isinstance(value, (list, tuple)) else (value,)
    return tuple(normalize_dimension_value(dimension, str(item)) for item in items)


def brief_genre(
    directive: AdaptedDirective, *, library: TemplateLibrary | None = None
) -> tuple[str, str | None]:
    """The brief's genre, or one inferred from its use case (with the note recording it)."""
    lib = library or default_template_library()
    raw_genre = directive.brief.get("genre")
    if _present(raw_genre):
        return normalize_dimension_value("genre", str(raw_genre)), None
    use_cases = (_token_tuple("use_case", directive.brief["use_case"])
                 if _present(directive.brief.get("use_case")) else ())
    return lib.infer_genre(use_cases, directive.directive_id)


def _brief_subgenre(directive: AdaptedDirective) -> str | None:
    raw = directive.brief.get("subgenre")
    return normalize_dimension_value("subgenre", str(raw)) if _present(raw) else None


def brief_template(
    directive: AdaptedDirective, *, library: TemplateLibrary | None = None,
    recent_subgenres: tuple[str, ...] = (),
    subgenre_performance: SubgenrePerformance | None = None,
) -> tuple[GenreTemplate, str | None]:
    """The brief's template: its sub-style's when the genre lists it, else the genre's.

    When the genre lists sub-styles and the brief names none, or one not listed, P3 picks
    one (:meth:`TemplateLibrary.choose_subgenre` over ``recent_subgenres``) and the note
    records it. A genre with no sub-style templates ignores the brief's subgenre, as before.
    """
    lib = library or default_template_library()
    genre, _ = brief_genre(directive, library=lib)
    subgenre = _brief_subgenre(directive)
    listed = lib.subgenres(genre)
    if listed and subgenre not in listed:
        subgenre = lib.choose_subgenre(genre, directive.directive_id, recent_subgenres,
                                       subgenre_performance)
    template = lib.for_subgenre(genre, subgenre)
    return template, brief_subgenre_note(directive, template.genome, library=lib)


def brief_subgenre_note(
    directive: AdaptedDirective, genome: ContentGenome, *, library: TemplateLibrary | None = None
) -> str | None:
    """The note recording that P3 picked ``genome``'s sub-style instead of the brief's."""
    lib = library or default_template_library()
    subgenre = _brief_subgenre(directive)
    if genome.subgenre not in lib.subgenres(genome.genre) or subgenre == genome.subgenre:
        return None
    template = lib.for_subgenre(genome.genre, genome.subgenre).template_name
    if subgenre is None:
        return f"subgenre_chosen:{genome.subgenre}->{template}"
    return f"subgenre_unmatched:{subgenre}->{template}"


def brief_playlist_duration(
    directive: AdaptedDirective, *, library: TemplateLibrary | None = None
) -> tuple[DurationRange, str | None]:
    """The brief's playlist range: its bucket's, else the policy (with a note if mapped)."""
    lib = library or default_template_library()
    if not _present(directive.brief.get("duration_bucket")):
        return lib.playlist_duration_policy, None
    bucket = normalize_dimension_value("duration_bucket", str(directive.brief["duration_bucket"]))
    return lib.playlist_duration_or_policy(bucket)


ROTATED_PACKAGING: Final[tuple[str, ...]] = ("visual_motion_profile", "thumbnail_family",
                                      "title_archetype")
"""Genome dimensions a manual-supply design rotates from history (plan §1.5)."""


DIRECTED_DIMENSIONS: Final[tuple[str, ...]] = ("visual_world", "thumbnail_family",
                                               "visual_motion_profile")
"""Genome dimensions the owner's video brief may name (variety plan 2026-11-28 §2.1)."""
CONCEPT_LIMIT: Final[int] = 128
"""Characters of a concept (the title spec's pattern; :func:`video_concept` cuts there)."""


def packaging_gap(choices: int) -> int:
    """How many of the latest videos a directed thumbnail family or motion profile may not
    repeat: half the template's choices, at least one (6 families: 3 videos; 3 profiles:
    the last video)."""
    return max(1, choices // 2)


def resolve_direction(
    directive: AdaptedDirective, direction: Mapping[str, Any] | None, *,
    library: TemplateLibrary | None = None, recent_subgenres: tuple[str, ...] = (),
    recent_visual_worlds: tuple[str, ...] = (),
    recent_packaging: Mapping[str, tuple[str, ...]] | None = None,
    subgenre_performance: SubgenrePerformance | None = None,
) -> tuple[dict[str, str], str | None, tuple[str, ...]]:
    """The owner's video brief (the Studio's Start, plan §2.1) checked against the
    template and the recent rules: ``(honoured dimensions, honoured concept, notes)``.

    A world must be one of the template's alternatives and not one of
    ``recent_visual_worlds`` (P6 refuses those); a thumbnail family or motion profile one
    of the template's alternatives and not used by the last :func:`packaging_gap` videos.
    A concept is kept when it is 1..:data:`CONCEPT_LIMIT` characters with no braces or
    URL. Anything else is refused (P3 then chooses as without a brief), with a note."""
    if not direction:
        return {}, None, ()
    lib = library or default_template_library()
    template = brief_template(directive, library=lib, recent_subgenres=recent_subgenres,
                              subgenre_performance=subgenre_performance)[0]
    honoured: dict[str, str] = {}
    notes: list[str] = []
    for dimension in DIRECTED_DIMENSIONS:
        raw = direction.get(dimension)
        if not _present(raw):
            continue
        value = normalize_dimension_value(dimension, str(raw))
        listed = tuple(template.alternatives.get(dimension)
                       or (getattr(template.genome, dimension),))
        if dimension == "visual_world":
            recent = recent_visual_worlds
        else:
            recent = tuple((recent_packaging or {}).get(dimension, ()))[
                :packaging_gap(len(listed))]
        if value not in listed:
            notes.append(f"direction_refused:{dimension}={value}:not_in_template")
        elif value in recent:
            notes.append(f"direction_refused:{dimension}={value}:recent")
        else:
            honoured[dimension] = value
            notes.append(f"direction_honoured:{dimension}={value}")
    concept = " ".join(str(direction.get("concept") or "").split())
    if concept:
        if len(concept) > CONCEPT_LIMIT or any(c in concept for c in "{}") or re.search(
                r"https?://|www\.", concept, re.IGNORECASE):
            notes.append("direction_refused:concept")
            concept = ""
        else:
            notes.append("direction_honoured:concept")
    return honoured, concept or None, tuple(notes)


def build_genome_from_directive(
    directive: AdaptedDirective, *, library: TemplateLibrary | None = None,
    recent_subgenres: tuple[str, ...] = (), recent_visual_worlds: tuple[str, ...] = (),
    recent_packaging: Mapping[str, tuple[str, ...]] | None = None,
    directed: Mapping[str, str] | None = None,
    subgenre_performance: SubgenrePerformance | None = None,
) -> ContentGenome:
    """Build the base genome: the brief's template (:func:`brief_template`: the sub-style's,
    else the genre's), overridden where the brief is explicit.

    A brief that names no genre gets one from its use case (:func:`brief_genre`, owner
    decision 2026-10-31); a named genre without a template is refused (``unknown_genre``). Brief dimensions that are unset
    are open, so the template's default applies, except the playlist range: a named
    ``duration_bucket`` sets it to the bucket's declared range when that lies inside the
    policy; an open, unknown or out-of-policy one gets the policy range (ADR-0036 as
    amended 2026-10-31, recorded on the experiment). ``recent_subgenres`` (newest first)
    steers the sub-style P3 picks when the brief names none, with
    ``subgenre_performance`` (the channel's YouTube results per sub-style) when given. A brief that names no visual
    world keeps the template's unless it is in ``recent_visual_worlds`` (newest first);
    then a fresh one of the template's alternatives is taken (:func:`choose_fresh`), so
    consecutive videos do not share a visual world (growth spec, 2026-11-03).

    ``recent_packaging`` (manual supply, variety plan 2026-11-28 §1.5): the motion
    profile, thumbnail family and title archetype of the latest videos, newest first, by
    dimension. P3 then designs only the control package, so these were the template's on
    every video; each is taken least recently used from the template's alternatives
    (:func:`choose_fresh`). ``None``: the template's.

    ``directed``: the owner's brief as :func:`resolve_direction` honoured it; each value
    replaces the choice above.
    """
    lib = library or default_template_library()
    brief = directive.brief
    template = brief_template(directive, library=lib, recent_subgenres=recent_subgenres,
                              subgenre_performance=subgenre_performance)[0]
    base = template.genome

    updates: dict[str, Any] = {}
    if _present(brief.get("mood")):
        moods = _token_tuple("mood", brief["mood"])
        if template.mood_limits is not None:  # review #43: P1 moods stay inside identity
            moods = tuple(mood for mood in moods if mood in template.mood_limits)
        if moods:
            updates["mood"] = moods
    if _present(brief.get("use_case")):
        updates["use_case"] = _token_tuple("use_case", brief["use_case"])
    if _present(brief.get("language")):
        updates["language"] = normalize_dimension_value("language", str(brief["language"]))
    # Review #36: a brief world (from P1 title words) is kept only when the template
    # allows it and it is not recent; otherwise the template's own world, or a fresh one.
    worlds = tuple(template.alternatives.get("visual_world") or (base.visual_world,))
    named = (normalize_dimension_value("visual_world", str(brief["visual_world"]))
             if _present(brief.get("visual_world")) else None)
    if named is not None and named in worlds and named not in recent_visual_worlds:
        updates["visual_world"] = named
    elif base.visual_world in recent_visual_worlds:
        updates["visual_world"] = choose_fresh(
            worlds, f"{directive.directive_id}:visual_world", recent_visual_worlds)
    if recent_packaging is not None:
        for dimension in ROTATED_PACKAGING:
            listed = tuple(template.alternatives.get(dimension) or (getattr(base, dimension),))
            updates[dimension] = choose_fresh(listed, f"{directive.directive_id}:{dimension}",
                                              tuple(recent_packaging.get(dimension, ())))
    updates.update(directed or {})
    if _present(brief.get("vocal_mode")):
        token = normalize_dimension_value("vocal_mode", str(brief["vocal_mode"]))
        try:
            vocal_mode = VocalMode(token)
        except ValueError as exc:
            raise GenomeBuildError(
                "unknown_vocal_mode",
                f"Brief vocal_mode {token!r} is not one of {[m.value for m in VocalMode]}",
                field_paths=["brief.vocal_mode"],
            ) from exc
        updates["vocal_mode"] = vocal_mode
        if vocal_mode is VocalMode.INSTRUMENTAL:
            updates["vocal_gender"] = VocalGender.NONE
    updates["playlist_duration"], _ = brief_playlist_duration(directive, library=lib)

    dumped = base.model_dump()
    dumped.update(updates)
    if "language" in updates and dumped["vocal_mode"] == VocalMode.INSTRUMENTAL:
        dumped["language"] = "instrumental"  # review #43: a brief never sets a sung language
    return ContentGenome.model_validate(dumped)
