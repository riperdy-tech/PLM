"""How each sub-style has performed on the channel, from YouTube's own numbers.

Variety plan 2026-11-28, finding 11: "performance reaches almost nothing... only P2's
bandit learns, from a reward without CTR or retention". Phase 1.2 stored CTR, view
duration and the growth spec's daily verdicts (``analytics.video_verdicts_daily``), but
nothing fed them back into the choice of style, and P2's own D28 reward has never been
applied (no ``ar_reward_observation`` row by 2026-12-04). This module closes that gap
(owner 2026-12-04: "make it pick based on what actually performs").

The measure is **watch minutes earned in the first week**: first-week impressions x the
growth spec's watch minutes per 1,000 impressions (``wti`` = 1,000 x CTR x average view
minutes, ADR-0045 section 7.3) / 1,000. It rewards the click, the watch *and* how widely
YouTube showed the video. ``wti`` alone (ADR-0047 as first shipped) scored a style
YouTube barely showed as the channel's best: the two retro-synth videos got 25 and 37
first-week impressions against ~900-1,300 for the others, but the few who clicked
watched long (owner 2026-12-14: "fix Automatic"). Each measured video is compared with
the channel's median, on a log scale (``ln(minutes / median)``: twice the median is
+0.69, half is -0.69). A sub-style's score is a normal-normal posterior over its videos'
log ratios, starting at 0 ("like the channel") with :data:`PRIOR_VARIANCE`; each video
counts by how much of its first week has passed (``min(age, 7) / 7``): few impressions
are now the finding, not noise to be discounted. A sub-style never made keeps the prior:
it is drawn with the widest spread, which is the exploration.

Two places use it:

* P2 (``autonomous_ar.decisioning.cycle``), when it picks: one draw per sub-style from
  its posterior (its own seeded stream, so the arms' Thompson draws are unchanged), adding
  ``WEIGHT * clamp(draw, -1, 1)`` to every arm of that sub-style.
* P3 (``experiments.genome.engine.choose_subgenre``), for an arm that names no sub-style
  (most of P2's arms): among the sub-styles outside the recent window, the one with the
  highest draw (Thompson sampling), seeded by the directive.

Verdicts (``channel_rules``): ``double_down`` (a week or older, over 2x the channel's
watch minutes per impression) is the spec's "make 2-3 sibling videos"; such a sub-style
is exempt from the recent-styles rule for the next cycles. Videos under
:data:`MIN_AGE_DAYS` days, without a ``wti`` or without a known sub-style do not count
toward a sub-style, but every measured video counts toward the channel's median.

Read-only, and empty when the analytics tables are absent (a phase deployed alone, the
unit tests' SQLite harness): then nothing changes.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from statistics import median
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.orm import Session

from .channel_memory import VideoMemory, load_channel_memory

__all__ = [
    "FIRST_WEEK_DAYS",
    "MIN_AGE_DAYS",
    "PRIOR_VARIANCE",
    "RETIRE_AFTER_VIDEOS",
    "VIDEO_VARIANCE",
    "WEIGHT",
    "ChannelPerformance",
    "MeasuredVideo",
    "StyleScore",
    "load_channel_performance",
    "score_styles",
    "style_bonus",
    "thompson_pick",
]

MIN_AGE_DAYS: Final[int] = 3
"""The spec's 72 h: a younger video's numbers are not judged (``channel_rules``)."""
FIRST_WEEK_DAYS: Final[int] = 7
"""A video counts fully once its first week is over; a younger one by the share passed."""
PRIOR_VARIANCE: Final[float] = 0.25
"""Spread of a sub-style's score before any video (standard deviation 0.5 on the log
scale: from about 0.6x to 1.6x the channel's median)."""
VIDEO_VARIANCE: Final[float] = 0.5
"""How much one fully weighted video's log ratio scatters around its sub-style's true
score (videos of one style differ by title, picture and timing)."""
WEIGHT: Final[float] = 0.15
"""Largest change to an arm's draw (draws and posterior means lie in [0, 1]; P1's prior
moves a mean at most 0.2 either side of 0.5). Large enough to decide between arms of
similar market evidence, not enough to override a clear market or bandit lead."""
DOUBLE_DOWN: Final[str] = "double_down"
RETIRE_AFTER_VIDEOS: Final[int] = 3
"""Videos past their first week a sub-style needs before it can be retired (owner
2026-12-14): retired when even the upper end of its score (one standard deviation above
the mean) is below the channel's median. Automatic no longer picks it; the owner still can."""


@dataclass(frozen=True, slots=True)
class MeasuredVideo:
    """The newest verdict row of one video (``analytics.video_verdicts_daily``)."""

    video_id: str
    subgenre: str | None
    verdict: str
    age_days: int
    impressions: int
    wti: float
    published_at: datetime | None = None
    first_week_impressions: int | None = None
    """Impressions in the first 7 days (``channel_rules``); ``impressions`` when absent."""

    @property
    def first_week_minutes(self) -> float:
        """Watch minutes the video earned from its first week's impressions."""
        reach = (self.first_week_impressions if self.first_week_impressions is not None
                 else self.impressions)
        return max(reach, 1) * self.wti / 1000.0


@dataclass(frozen=True, slots=True)
class StyleScore:
    subgenre: str
    videos: int
    impressions: int
    mean: float
    """Posterior mean of ``ln(first-week minutes / channel median)``; 0 is "like the
    channel"."""
    variance: float
    wti: float | None
    """Impression-weighted watch minutes per 1,000 impressions of its videos."""
    double_down: bool
    settled_videos: int = 0
    """Its videos past their first week (counted fully)."""

    @property
    def retired(self) -> bool:
        """Clearly below the channel after :data:`RETIRE_AFTER_VIDEOS` settled videos (a
        style the last verdict says to double down on is never retired)."""
        return (self.settled_videos >= RETIRE_AFTER_VIDEOS and not self.double_down
                and self.mean + math.sqrt(self.variance) < 0.0)

    @property
    def ratio(self) -> float:
        """The mean as a multiple of the channel's median (1.0 = like the channel)."""
        return math.exp(self.mean)


@dataclass(frozen=True, slots=True)
class ChannelPerformance:
    median_wti: float | None
    measured_videos: int
    styles: Mapping[str, StyleScore]
    median_first_week_minutes: float | None = None

    @property
    def double_down(self) -> frozenset[str]:
        return frozenset(s for s, score in self.styles.items() if score.double_down)

    @property
    def retired(self) -> frozenset[str]:
        return frozenset(s for s, score in self.styles.items() if score.retired)

    def score(self, subgenre: str) -> StyleScore:
        """A sub-style's score; the prior for one never measured."""
        return self.styles.get(subgenre) or StyleScore(
            subgenre=subgenre, videos=0, impressions=0, mean=0.0,
            variance=PRIOR_VARIANCE, wti=None, double_down=False)


EMPTY: Final[ChannelPerformance] = ChannelPerformance(None, 0, {})


def _weight(age_days: int) -> float:
    return min(age_days, FIRST_WEEK_DAYS) / FIRST_WEEK_DAYS


def score_styles(videos: Iterable[MeasuredVideo]) -> ChannelPerformance:
    """Each sub-style's posterior over its videos' log ratios to the channel median."""
    measured = [v for v in videos if v.wti > 0 and v.age_days >= MIN_AGE_DAYS]
    if not measured:
        return EMPTY
    base = median(v.first_week_minutes for v in measured)
    grouped: dict[str, list[MeasuredVideo]] = {}
    for video in measured:
        if video.subgenre:
            grouped.setdefault(video.subgenre, []).append(video)
    styles: dict[str, StyleScore] = {}
    for subgenre, group in grouped.items():
        precision = 1.0 / PRIOR_VARIANCE
        weighted = 0.0
        for video in group:
            w = _weight(video.age_days)
            precision += w / VIDEO_VARIANCE
            weighted += w * math.log(video.first_week_minutes / base) / VIDEO_VARIANCE
        impressions = sum(v.impressions for v in group)
        wti = (sum(v.wti * v.impressions for v in group) / impressions if impressions
               else None)
        newest = max(group, key=lambda v: (v.published_at is not None, v.published_at
                                           or datetime.min, -v.age_days))
        styles[subgenre] = StyleScore(
            subgenre=subgenre, videos=len(group), impressions=impressions,
            mean=weighted / precision, variance=1.0 / precision,
            wti=None if wti is None else round(wti, 1),
            double_down=newest.verdict == DOUBLE_DOWN,
            settled_videos=sum(v.age_days >= FIRST_WEEK_DAYS for v in group))
    return ChannelPerformance(median_wti=round(median(v.wti for v in measured), 1),
                              measured_videos=len(measured), styles=styles,
                              median_first_week_minutes=round(base, 1))


def style_bonus(performance: ChannelPerformance, subgenres: Iterable[str],
                rng: random.Random) -> dict[str, float]:
    """One posterior draw per sub-style (sorted, so the stream is stable), as an amount
    to add to the draw of each of its arms; a retired sub-style gets the full penalty."""
    bonus: dict[str, float] = {}
    for subgenre in sorted(set(subgenres)):
        score = performance.score(subgenre)
        draw = rng.gauss(score.mean, math.sqrt(score.variance))
        bonus[subgenre] = -WEIGHT if score.retired else WEIGHT * max(-1.0, min(1.0, draw))
    return bonus


def thompson_pick(performance: ChannelPerformance, candidates: Iterable[str],
                  rng: random.Random) -> str:
    """The candidate (non-empty) with the highest posterior draw (sorted, so the stream is
    stable): a style proven above the channel's median wins most often, one below it
    loses to styles never tried, which are drawn from the prior (exploration). A retired
    sub-style is left out while another candidate remains."""
    ordered = sorted(set(candidates))
    ordered = [s for s in ordered if not performance.score(s).retired] or ordered
    draws = {}
    for subgenre in ordered:
        score = performance.score(subgenre)
        draws[subgenre] = rng.gauss(score.mean, math.sqrt(score.variance))
    return max(ordered, key=lambda s: draws[s])


def _latest_verdicts(conn: Any) -> list[Mapping[str, Any]]:
    if not sa.inspect(conn).has_table("video_verdicts_daily", schema="analytics"):
        return []
    return [dict(r) for r in conn.execute(sa.text(
        "select v.video_id, v.verdict, v.age_days, v.impressions, v.wti, "
        "v.first_week_impressions "
        "from analytics.video_verdicts_daily v "
        "join (select video_id, max(date_str) as date_str "
        "      from analytics.video_verdicts_daily group by video_id) n "
        "  on n.video_id = v.video_id and n.date_str = v.date_str")).mappings()]


def load_channel_performance(session: Any, *, brand_id: str, now: datetime | None = None,
                             memory: Iterable[VideoMemory] | None = None
                             ) -> ChannelPerformance:
    """The brand's sub-style scores: the newest verdict of every measured video, with the
    sub-style channel memory knows for it (P3's genome). ``memory`` (the brand's channel
    memory) is read at ``now`` when not given."""
    conn = session.connection() if isinstance(session, Session) else session
    rows = _latest_verdicts(conn)
    if not rows:
        return EMPTY
    known = {row.youtube_video_id: row
             for row in (memory if memory is not None
                         else load_channel_memory(session, brand_id=brand_id, as_of=now))
             if row.uploaded and row.youtube_video_id}
    videos = []
    for row in rows:
        if row["wti"] is None or row["impressions"] is None:
            continue
        # A video channel memory does not know (uploaded by hand before the pipeline)
        # has no sub-style but still sets the channel's median.
        found = known.get(str(row["video_id"]))
        videos.append(MeasuredVideo(
            video_id=str(row["video_id"]),
            subgenre=found.subgenre if found is not None else None,
            verdict=str(row["verdict"]), age_days=int(row["age_days"]),
            impressions=int(row["impressions"]), wti=float(row["wti"]),
            published_at=found.at if found is not None else None,
            first_week_impressions=(None if row.get("first_week_impressions") is None
                                    else int(row["first_week_impressions"]))))
    return score_styles(videos)
