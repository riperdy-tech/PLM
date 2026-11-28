"""The sound thresholds fitted to the owner's ears (variety plan phase 3, 2026-11-29).

**Fit** (:func:`fit_sound_policy`, behind ``plm media fit-sound-policy``). From the
latest label of each pair in ``data/listening-labels.json`` (:mod:`..audio.pair_listening`;
labels of another extractor version are left out, their distances are not comparable):

* **Song threshold.** The sound distance that best separates the pairs the owner called
  *similar* from the *different* ones: every midpoint between two neighbouring labelled
  distances is tried and the one with the highest balanced accuracy (Youden's J, the mean
  of the two classes' hit rates, so a lopsided label count does not decide it) wins; on
  a tie the smallest (fewer warnings). Its similarity ``1 - d`` becomes the song
  warning's fallback, and its rank in the channel's own distribution (each past song's
  nearest song in another past video, as :func:`.sound_variance.nearest_past_songs`
  compares) the warning percentile, so with history the warning sits at the same place.
* **Album threshold.** Cross-video labels grouped by their two videos: a video pair is
  similar when most of its labelled song pairs are; the album (centroid) similarity
  stored with the labels is then split the same way. Only with
  :data:`MIN_VIDEO_PAIRS_FOR_ALBUM` decided video pairs of both kinds; else unchanged.
* **Sequencing.** The contrast term's distance threshold is the song threshold (below it
  two songs sound alike to the owner). Its weight is kept: labels say which songs sound
  alike, not how much transition smoothness to give up for it.
* **Block weights** (texture, MFCC, rhythm, ...), only with
  :data:`MIN_LABELS_FOR_BLOCK_WEIGHTS` labels: each block weighs by how well it alone
  separates the classes (AUC - 0.5, floored at 0); kept only when that improves the
  balanced accuracy by at least 0.02, else the extractor's defaults stay.

The report gives accuracy with the fitted threshold, leave-one-out (each label predicted
by a threshold fitted without it) and with today's untuned thresholds. Under
:data:`MIN_LABELS_TO_APPLY` labelled pairs, or fewer than :data:`MIN_PER_CLASS` of either
answer, nothing may be applied.

**Policy file** (``--apply``): ``data/sound-policy.json`` (``PLM_SOUND_POLICY_FILE``), format
``sound-policy-v1``: ``version`` (``sound-policy-`` + a hash of the values, so the same
labels give the same file), ``extractor_version``, ``song_contrast`` (``warn_percentile``,
``fallback_similarity``, ``album_warn_percentile``, ``album_fallback_similarity``; ``null``:
the default), ``sequencing`` (``contrast_threshold``, ``contrast_weight``),
``distance_weights`` (``null``: defaults), ``labels`` and the ``fit`` report. P6 loads it at
each assembly (:func:`load_sound_policy`); a missing, unreadable or other-extractor file
means the defaults. The version rides in the render report (``song_contrast.tuning``,
``sequencing.policy.tuning``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from ..audio.song_features import DISTANCE_WEIGHTS, EXTRACTOR_VERSION
from .sequencer import DEFAULT_SEQUENCING_POLICY, SequencingPolicy
from .sound_variance import DEFAULT_SONG_CONTRAST_POLICY, SongContrastPolicy

__all__ = [
    "DEFAULT_POLICY_PATH", "MIN_LABELS_FOR_BLOCK_WEIGHTS", "MIN_LABELS_TO_APPLY",
    "MIN_PER_CLASS", "MIN_VIDEO_PAIRS_FOR_ALBUM", "POLICY_ENV", "POLICY_FORMAT", "FitResult",
    "SoundPolicy", "ThresholdFit", "combined_distance", "fit_sound_policy",
    "load_sound_policy", "youden_threshold",
]

logger = logging.getLogger(__name__)

POLICY_FORMAT: Final[str] = "sound-policy-v1"
POLICY_ENV: Final[str] = "PLM_SOUND_POLICY_FILE"
DEFAULT_POLICY_PATH: Final[Path] = Path("data/sound-policy.json")
MIN_LABELS_TO_APPLY: Final[int] = 30
MIN_PER_CLASS: Final[int] = 3
MIN_LABELS_FOR_BLOCK_WEIGHTS: Final[int] = 100
MIN_VIDEO_PAIRS_FOR_ALBUM: Final[int] = 6
_WEIGHT_GAIN: Final[float] = 0.02
_PERCENTILE_RANGE: Final[tuple[float, float]] = (50.0, 99.9)


@dataclass(frozen=True, slots=True)
class ThresholdFit:
    threshold: float
    balanced_accuracy: float
    accuracy: float
    true_positive: int
    false_negative: int
    true_negative: int
    false_positive: int

    def to_json(self) -> dict[str, Any]:
        return {"threshold": round(self.threshold, 6),
                "balanced_accuracy": round(self.balanced_accuracy, 4),
                "accuracy": round(self.accuracy, 4), "tp": self.true_positive,
                "fn": self.false_negative, "tn": self.true_negative,
                "fp": self.false_positive}


def _evaluate(values: Sequence[float], positives: Sequence[bool], threshold: float, *,
              positive_below: bool) -> ThresholdFit:
    tp = fn = tn = fp = 0
    for value, positive in zip(values, positives, strict=True):
        predicted = value < threshold if positive_below else value >= threshold
        if positive:
            tp, fn = tp + predicted, fn + (not predicted)
        else:
            fp, tn = fp + predicted, tn + (not predicted)
    rates = [tp / (tp + fn) if tp + fn else 0.0, tn / (tn + fp) if tn + fp else 0.0]
    return ThresholdFit(threshold, sum(rates) / 2, (tp + tn) / max(1, len(values)),
                        tp, fn, tn, fp)


def youden_threshold(values: Sequence[float], positives: Sequence[bool], *,
                     positive_below: bool) -> ThresholdFit:
    """The midpoint between neighbouring values with the best balanced accuracy (the
    smallest on a tie). ``positive_below``: a value under the threshold predicts the
    positive class (a distance), else at or above it (a similarity)."""
    distinct = sorted(set(values))
    if len(distinct) < 2:
        raise ValueError("need at least two distinct values")
    best: ThresholdFit | None = None
    for low, high in pairwise(distinct):
        fit = _evaluate(values, positives, (low + high) / 2, positive_below=positive_below)
        if best is None or fit.balanced_accuracy > best.balanced_accuracy + 1e-12:
            best = fit
    assert best is not None
    return best


def _leave_one_out(values: Sequence[float], positives: Sequence[bool]) -> dict[str, Any]:
    """Each label predicted by a distance threshold fitted on all the others."""
    predicted: list[bool] = []
    for i in range(len(values)):
        rest = [v for j, v in enumerate(values) if j != i]
        labels = [p for j, p in enumerate(positives) if j != i]
        if len(set(rest)) < 2:
            predicted.append(False)
            continue
        predicted.append(values[i] < youden_threshold(rest, labels,
                                                      positive_below=True).threshold)
    # Score the predictions as a threshold fit would (0/1 "distances", threshold 0.5).
    scored = _evaluate([0.0 if p else 1.0 for p in predicted], positives, 0.5,
                       positive_below=True).to_json()
    return {**scored, "threshold": None}


def combined_distance(blocks: Mapping[str, float | None],
                      weights: Mapping[str, float]) -> float | None:
    """A song distance from its stored block distances, as
    :func:`~..audio.song_features.distance_matrix` combines them."""
    known = [(weights.get(name, 0.0), value) for name, value in blocks.items()
             if value is not None]
    total = sum(w for w, _ in known)
    if total <= 0:
        return None
    return min(1.0, max(0.0, sum(w * v for w, v in known) / total))


def _auc(values: Sequence[float], positives: Sequence[bool]) -> float | None:
    """How often a *different* pair has the larger block distance than a *similar* one."""
    similar = [v for v, p in zip(values, positives, strict=True) if p]
    different = [v for v, p in zip(values, positives, strict=True) if not p]
    if not similar or not different:
        return None
    wins = sum(1.0 if d > s else 0.5 if d == s else 0.0 for d in different for s in similar)
    return wins / (len(similar) * len(different))


@dataclass(frozen=True, slots=True)
class FitResult:
    report: dict[str, Any]
    policy: dict[str, Any] | None
    """The policy file's content; ``None`` when it may not be applied (see ``refused``)."""
    refused: str | None


def _latest(records: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    by_pair: dict[str, Mapping[str, Any]] = {}
    for record in records:
        by_pair[str(record.get("pair_id"))] = record
    return [by_pair[key] for key in sorted(by_pair)]


def _usable(record: Mapping[str, Any]) -> bool:
    distance = record.get("distance")
    return (record.get("overall") in ("similar", "different")
            and isinstance(distance, int | float) and math.isfinite(distance))


def _percentile_rank(value: float, reference: Sequence[float]) -> float:
    rank = 100.0 * sum(r < value for r in reference) / len(reference)
    return round(min(_PERCENTILE_RANGE[1], max(_PERCENTILE_RANGE[0], rank)), 1)


def _fit_block_weights(labelled: Sequence[Mapping[str, Any]], positives: list[bool],
                       default_fit: ThresholdFit) -> tuple[dict[str, float] | None,
                                                           dict[str, Any]]:
    report: dict[str, Any] = {"applied": False, "minimum_labels": MIN_LABELS_FOR_BLOCK_WEIGHTS}
    blocks = [r.get("block_distances") for r in labelled]
    if not all(isinstance(b, Mapping) for b in blocks):
        report["reason"] = "labels without block distances"
        return None, report
    aucs: dict[str, float | None] = {}
    for name in DISTANCE_WEIGHTS:
        pairs = [(float(v), p) for b, p in zip(blocks, positives, strict=True)
                 if isinstance(b, Mapping) and isinstance(v := b.get(name), int | float)]
        aucs[name] = None if not pairs else _auc([v for v, _ in pairs], [p for _, p in pairs])
    report["block_auc"] = {k: None if v is None else round(v, 4) for k, v in aucs.items()}
    if len(labelled) < MIN_LABELS_FOR_BLOCK_WEIGHTS:
        report["reason"] = f"{len(labelled)} labels; block weights need " \
                           f"{MIN_LABELS_FOR_BLOCK_WEIGHTS}"
        return None, report
    raw = {k: max(0.0, v - 0.5) for k, v in aucs.items() if v is not None}
    if sum(raw.values()) <= 0:
        report["reason"] = "no block separates the answers"
        return None, report
    weights = {k: round(v / sum(raw.values()), 4) for k, v in sorted(raw.items())}
    distances = [combined_distance(b, weights) for b in blocks if isinstance(b, Mapping)]
    if any(d is None for d in distances) or len({d for d in distances}) < 2:
        report["reason"] = "the fitted weights leave pairs unmeasured"
        return None, report
    fit = youden_threshold([float(d) for d in distances if d is not None], positives,
                           positive_below=True)
    report["fitted_balanced_accuracy"] = round(fit.balanced_accuracy, 4)
    if fit.balanced_accuracy < default_fit.balanced_accuracy + _WEIGHT_GAIN:
        report["reason"] = "no clear gain over the default weights"
        return None, report
    report["applied"] = True
    report["weights"] = weights
    return weights, report


def _fit_album(labelled: Sequence[Mapping[str, Any]], reference: Sequence[float] | None
               ) -> tuple[float | None, float | None, dict[str, Any]]:
    votes: dict[tuple[str, str], list[bool]] = defaultdict(list)
    similarity: dict[tuple[str, str], float] = {}
    for record in labelled:
        value = record.get("album_similarity")
        if record.get("scope") != "cross_video" or not isinstance(value, int | float):
            continue
        key = tuple(sorted((str(record.get("left_media_package_id")),
                            str(record.get("right_media_package_id")))))
        votes[(key[0], key[1])].append(record.get("overall") == "similar")
        similarity[(key[0], key[1])] = float(value)
    decided = {k: sum(v) > len(v) / 2 for k, v in votes.items() if sum(v) * 2 != len(v)}
    report: dict[str, Any] = {"video_pairs": len(decided),
                              "minimum_video_pairs": MIN_VIDEO_PAIRS_FOR_ALBUM}
    positives = [decided[k] for k in sorted(decided)]
    values = [similarity[k] for k in sorted(decided)]
    if (len(decided) < MIN_VIDEO_PAIRS_FOR_ALBUM or sum(positives) < 2
            or len(positives) - sum(positives) < 2 or len(set(values)) < 2):
        return None, None, {**report, "fitted": False,
                            "reason": "too few labelled video pairs of both kinds"}
    fit = youden_threshold(values, positives, positive_below=False)
    percentile = None if not reference else _percentile_rank(fit.threshold, reference)
    return fit.threshold, percentile, {**report, "fitted": True,
                                       "similarity_threshold": round(fit.threshold, 6),
                                       "warn_percentile": percentile,
                                       "fit": fit.to_json()}


def fit_sound_policy(records: Iterable[Mapping[str, Any]], *,
                     song_reference: Sequence[float] | None = None,
                     album_reference: Sequence[float] | None = None,
                     song_policy: SongContrastPolicy = DEFAULT_SONG_CONTRAST_POLICY,
                     sequencing: SequencingPolicy = DEFAULT_SEQUENCING_POLICY,
                     ) -> FitResult:
    """Fit the thresholds to the labels (see the module docstring). ``song_reference`` /
    ``album_reference``: the channel's distributions
    (:func:`.sound_variance.reference_similarities`), for the matching percentiles."""
    latest = _latest(records)
    current = [r for r in latest if r.get("extractor_version") == EXTRACTOR_VERSION]
    labelled = [r for r in current if _usable(r)]
    positives = [r.get("overall") == "similar" for r in labelled]
    similar, different = sum(positives), len(positives) - sum(positives)
    report: dict[str, Any] = {"labels": {
        "pairs": len(latest), "used": len(labelled), "similar": similar,
        "different": different, "other_extractor": len(latest) - len(current),
        "minimum_to_apply": MIN_LABELS_TO_APPLY}}
    distances = [float(r["distance"]) for r in labelled]
    if similar == 0 or different == 0 or len(set(distances)) < 2:
        report["song"] = {"distance_threshold": None}
        return FitResult(report, None, "the labels need both answers, similar and different")

    weights, block_report = _fit_block_weights(
        labelled, positives,
        youden_threshold(distances, positives, positive_below=True))
    if weights is not None:
        distances = [float(combined_distance(r["block_distances"], weights) or 0.0)
                     for r in labelled]
    fit = youden_threshold(distances, positives, positive_below=True)
    threshold = round(fit.threshold, 6)
    percentile = None if not song_reference else _percentile_rank(1 - threshold,
                                                                  song_reference)
    report["song"] = {
        "distance_threshold": threshold,
        "similarity_threshold": round(1 - threshold, 6),
        "fitted": fit.to_json(),
        "leave_one_out": _leave_one_out(distances, positives),
        "default_warning": _evaluate(distances, positives, 1 - song_policy.fallback_similarity,
                                     positive_below=True).to_json(),
        "default_sequencing": _evaluate(distances, positives, sequencing.contrast_threshold,
                                        positive_below=True).to_json(),
        "warn_percentile": percentile,
        "percentile_basis": (f"channel_reference ({len(song_reference)} songs)"
                             if song_reference else "no channel reference: kept"),
    }
    album_threshold, album_percentile, report["album"] = _fit_album(labelled,
                                                                    album_reference)
    weight = float(sequencing.weights.get("contrast", 0.0))
    report["sequencing"] = {"contrast_threshold": threshold, "contrast_weight": weight,
                            "weight_basis": "kept: labels do not measure smoothness"}
    report["distance_weights"] = block_report

    refused = None
    if len(labelled) < MIN_LABELS_TO_APPLY:
        refused = f"{len(labelled)} labelled pairs; at least {MIN_LABELS_TO_APPLY} needed"
    elif min(similar, different) < MIN_PER_CLASS:
        refused = f"at least {MIN_PER_CLASS} pairs of each answer needed"
    if refused is not None:
        return FitResult(report, None, refused)

    values: dict[str, Any] = {
        "extractor_version": EXTRACTOR_VERSION,
        "song_contrast": {
            "warn_percentile": percentile,
            "fallback_similarity": round(1 - threshold, 6),
            "album_warn_percentile": album_percentile,
            "album_fallback_similarity": (None if album_threshold is None
                                          else round(album_threshold, 6)),
        },
        "sequencing": {"contrast_threshold": threshold, "contrast_weight": weight},
        "distance_weights": weights,
    }
    digest = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:12]
    labels_digest = hashlib.sha256(json.dumps(
        [[r["pair_id"], r["overall"]] for r in labelled]).encode()).hexdigest()
    policy = {"format": POLICY_FORMAT, "version": f"sound-policy-{digest}", **values,
              "labels": {**report["labels"], "sha256": labels_digest}, "fit": report}
    return FitResult(report, policy, None)


# --- runtime ----------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class SoundPolicy:
    """A loaded policy file (see the module docstring)."""

    version: str
    warn_percentile: float | None
    fallback_similarity: float
    album_warn_percentile: float | None
    album_fallback_similarity: float | None
    contrast_threshold: float
    contrast_weight: float
    distance_weights: Mapping[str, float] | None

    def song_contrast(self, base: SongContrastPolicy = DEFAULT_SONG_CONTRAST_POLICY
                      ) -> SongContrastPolicy:
        return replace(
            base, tuning=self.version, fallback_similarity=self.fallback_similarity,
            warn_percentile=(base.warn_percentile if self.warn_percentile is None
                             else self.warn_percentile),
            album_warn_percentile=self.album_warn_percentile,
            album_fallback_similarity=self.album_fallback_similarity,
            distance_weights=self.distance_weights)

    def sequencing(self, base: SequencingPolicy = DEFAULT_SEQUENCING_POLICY
                   ) -> SequencingPolicy:
        return replace(base, tuning=self.version, contrast_threshold=self.contrast_threshold,
                       weights=MappingProxyType({**base.weights,
                                                 "contrast": self.contrast_weight}),
                       distance_weights=self.distance_weights)


def _number(value: object, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not (
            math.isfinite(value) and low <= value <= high):
        raise ValueError(f"{value!r} is not a number in [{low}, {high}]")
    return float(value)


def _optional(value: object, low: float, high: float) -> float | None:
    return None if value is None else _number(value, low, high)


def load_sound_policy(path: Path | None = None, *,
                      env: Mapping[str, str] | None = None) -> SoundPolicy | None:
    """The tuned policy (``path``, else ``PLM_SOUND_POLICY_FILE``, else
    ``data/sound-policy.json``); ``None`` (the defaults apply) when there is none or it
    is unusable, which is logged: a tuning file never stops a render."""
    if path is None:
        configured = (os.environ if env is None else env).get(POLICY_ENV, "").strip()
        path = Path(configured) if configured else DEFAULT_POLICY_PATH
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("format") != POLICY_FORMAT:
            raise ValueError(f"not {POLICY_FORMAT}")
        if data.get("extractor_version") != EXTRACTOR_VERSION:
            raise ValueError(f"fitted for {data.get('extractor_version')!r}, "
                             f"features are {EXTRACTOR_VERSION!r}")
        song, seq = data["song_contrast"], data["sequencing"]
        raw_weights = data.get("distance_weights")
        weights = None if raw_weights is None else MappingProxyType({
            str(k): _number(v, 0.0, 1.0) for k, v in dict(raw_weights).items()})
        return SoundPolicy(
            version=str(data["version"]),
            warn_percentile=_optional(song.get("warn_percentile"), 0.0, 100.0),
            fallback_similarity=_number(song["fallback_similarity"], 0.0, 1.0),
            album_warn_percentile=_optional(song.get("album_warn_percentile"), 0.0, 100.0),
            album_fallback_similarity=_optional(song.get("album_fallback_similarity"),
                                                0.0, 1.0),
            contrast_threshold=_number(seq["contrast_threshold"], 0.0, 1.0),
            contrast_weight=_number(seq["contrast_weight"], 0.0, 10.0),
            distance_weights=weights)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("sound policy %s not used (defaults apply): %s", path, exc)
        return None
