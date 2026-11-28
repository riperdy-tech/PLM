"""Per-video daily performance: writers for the daily report and one read API (plan 1.2).

Three tables (revision ``0044b_video_performance``), each keyed by (video, day) so a rerun
replaces a day instead of duplicating it:

* ``analytics.video_reach_daily``: thumbnail impressions and CTR, one Reporting API reach
  day (``youtube_reporting_reach``).
* ``analytics.video_retention_daily``: average % viewed and the 30-second survival, read
  on a report day over publication..latest complete day (``youtube_analytics``).
* ``analytics.video_verdicts_daily``: the daily report's verdict and the facts it used
  (``channel_rules``).

Missing data stays NULL: nothing here fills a gap with a zero or a guess.

Read API for the channel memory (plan 1.1)::

    performance_by_video(session, ["videoId", ...]) -> {video_id: {
        "reach": None | {
            "days": int, "first_date": "YYYY-MM-DD", "last_date": "YYYY-MM-DD",
            "impressions": int, "ctr_pct": float | None,       # all stored days
            "last_7_days": {"impressions": int | None, "ctr_pct": float | None},
            "previous_7_days": {"impressions": int | None, "ctr_pct": float | None},
        },
        "retention": None | {
            "latest": {"date", "window_start", "window_end", "average_percentage_viewed",
                       "duration_seconds", "curve_points", "survival_30s_ratio",
                       "survival_30s_at_seconds"},
            "trend": [{"date", "average_percentage_viewed", "survival_30s_ratio"}, ...],
        },
        "verdict": None | {
            "latest": {"date", "verdict", "age_days", "impressions", "ctr_pct",
                       "avg_view_minutes", "first_week_impressions", "wti"},
            "history": [{"date", "verdict"}, ...],
        },
    }}

Every requested id is a key; a section is ``None`` when no row was stored. CTR is in
percent and impression-weighted; a window with no rows (or no impressions) has ``None``.
The 7-day windows end on the video's last stored reach day. Lists are oldest first.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ..evaluation.channel_rules import ChannelVerdict, VideoFacts
from ..ingestion.youtube_client import YouTubeRetentionReport
from ..ingestion.youtube_reach import ReachRow
from .models import VideoReachDailyRow, VideoRetentionDailyRow, VideoVerdictDailyRow

__all__ = [
    "REACH_SOURCE",
    "RETENTION_SOURCE",
    "VERDICT_SOURCE",
    "RetentionSummary",
    "performance_by_video",
    "record_reach_rows",
    "record_retention",
    "record_verdicts",
    "summarize_retention",
]

REACH_SOURCE: Final[str] = "youtube_reporting_reach"
RETENTION_SOURCE: Final[str] = "youtube_analytics"
VERDICT_SOURCE: Final[str] = "channel_rules"

SURVIVAL_SECONDS: Final[float] = 30.0
POINT_TOLERANCE: Final[float] = 0.015
"""Nearest curve point must lie within 1.5% of the video (``poll_live_analytics``'s rule)."""


@dataclass(frozen=True, slots=True)
class RetentionSummary:
    video_id: str
    window_start: date
    window_end: date
    average_percentage_viewed: float | None
    duration_seconds: float | None
    curve_points: int | None
    """``None``: the curve was not read; 0: YouTube returned no points."""
    survival_30s_ratio: float | None
    survival_30s_at_seconds: float | None


def summarize_retention(*, video_id: str, window_start: date, window_end: date,
                        average_percentage_viewed: float | None,
                        duration_seconds: float | None,
                        curve: YouTubeRetentionReport | None) -> RetentionSummary:
    """The curve point nearest 30 s, without interpolation; ``None`` when none is close."""
    ratio = at_seconds = None
    if curve is not None and duration_seconds is not None and duration_seconds > 0:
        target = SURVIVAL_SECONDS / duration_seconds
        nearest = min(curve.points, key=lambda p: abs(p.elapsed_video_fraction - target),
                      default=None)
        if nearest is not None and abs(nearest.elapsed_video_fraction - target) <= POINT_TOLERANCE:
            ratio = nearest.audience_watch_ratio
            at_seconds = round(nearest.elapsed_video_fraction * duration_seconds, 1)
    return RetentionSummary(
        video_id=video_id, window_start=window_start, window_end=window_end,
        average_percentage_viewed=average_percentage_viewed, duration_seconds=duration_seconds,
        curve_points=None if curve is None else len(curve.points),
        survival_30s_ratio=ratio, survival_30s_at_seconds=at_seconds)


def _upsert(session: Session, model: type[Any], key: tuple[str, str], values: dict[str, Any]) -> None:
    row = session.get(model, key)
    if row is None:
        session.add(model(video_id=key[0], date_str=key[1], **values))
        session.flush()
        return
    for name, value in values.items():
        setattr(row, name, value)


def record_reach_rows(session: Session, rows: Iterable[ReachRow], *, observed_at: datetime) -> int:
    """Store each (video, day) reach row; a stored day takes the newer value."""
    count = 0
    for row in rows:
        _upsert(session, VideoReachDailyRow, (row.video_id, row.date.isoformat()), {
            "channel_id": row.channel_id, "impressions": row.impressions,
            "ctr_ratio": row.ctr_ratio, "source": REACH_SOURCE, "observed_at": observed_at})
        count += 1
    session.flush()
    return count


def record_retention(session: Session, summary: RetentionSummary, *, channel_id: str,
                     day: date, observed_at: datetime) -> None:
    """Store the summary as read on report day ``day``."""
    _upsert(session, VideoRetentionDailyRow, (summary.video_id, day.isoformat()), {
        "channel_id": channel_id, "window_start": summary.window_start.isoformat(),
        "window_end": summary.window_end.isoformat(),
        "average_percentage_viewed": summary.average_percentage_viewed,
        "duration_seconds": summary.duration_seconds, "curve_points": summary.curve_points,
        "survival_30s_ratio": summary.survival_30s_ratio,
        "survival_30s_at_seconds": summary.survival_30s_at_seconds,
        "source": RETENTION_SOURCE, "observed_at": observed_at})
    session.flush()


def record_verdicts(session: Session, facts: Sequence[VideoFacts],
                    verdicts: Sequence[ChannelVerdict], *, channel_id: str, day: date,
                    observed_at: datetime) -> int:
    """Store each verdict of report day ``day`` with the facts it was computed from."""
    by_id = {f.video_id: f for f in facts}
    for verdict in verdicts:
        fact = by_id[verdict.video_id]
        _upsert(session, VideoVerdictDailyRow, (verdict.video_id, day.isoformat()), {
            "channel_id": channel_id, "verdict": verdict.verdict, "age_days": fact.age_days,
            "impressions": fact.impressions, "ctr_pct": fact.ctr_pct,
            "avg_view_minutes": fact.avg_view_minutes,
            "first_week_impressions": fact.first_week_impressions, "wti": verdict.wti,
            "source": VERDICT_SOURCE, "observed_at": observed_at})
    session.flush()
    return len(verdicts)


def _reach_window(rows: Sequence[VideoReachDailyRow]) -> dict[str, Any]:
    if not rows:
        return {"impressions": None, "ctr_pct": None}
    impressions = sum(r.impressions for r in rows)
    weighted = sum((Decimal(r.ctr_ratio) * r.impressions for r in rows), Decimal(0))
    ctr = None if not impressions else round(float(weighted * 100 / impressions), 3)
    return {"impressions": impressions, "ctr_pct": ctr}


def _reach(rows: Sequence[VideoReachDailyRow]) -> dict[str, Any] | None:
    if not rows:
        return None
    last = date.fromisoformat(rows[-1].date_str)
    recent_from = (last - timedelta(days=6)).isoformat()
    previous_from = (last - timedelta(days=13)).isoformat()
    return {
        "days": len(rows), "first_date": rows[0].date_str, "last_date": rows[-1].date_str,
        **_reach_window(rows),
        "last_7_days": _reach_window([r for r in rows if r.date_str >= recent_from]),
        "previous_7_days": _reach_window(
            [r for r in rows if previous_from <= r.date_str < recent_from]),
    }


def _retention(rows: Sequence[VideoRetentionDailyRow]) -> dict[str, Any] | None:
    if not rows:
        return None
    last = rows[-1]
    return {
        "latest": {
            "date": last.date_str, "window_start": last.window_start,
            "window_end": last.window_end,
            "average_percentage_viewed": last.average_percentage_viewed,
            "duration_seconds": last.duration_seconds, "curve_points": last.curve_points,
            "survival_30s_ratio": last.survival_30s_ratio,
            "survival_30s_at_seconds": last.survival_30s_at_seconds,
        },
        "trend": [{"date": r.date_str, "average_percentage_viewed": r.average_percentage_viewed,
                   "survival_30s_ratio": r.survival_30s_ratio} for r in rows],
    }


def _verdict(rows: Sequence[VideoVerdictDailyRow]) -> dict[str, Any] | None:
    if not rows:
        return None
    last = rows[-1]
    return {
        "latest": {
            "date": last.date_str, "verdict": last.verdict, "age_days": last.age_days,
            "impressions": last.impressions, "ctr_pct": last.ctr_pct,
            "avg_view_minutes": last.avg_view_minutes,
            "first_week_impressions": last.first_week_impressions, "wti": last.wti,
        },
        "history": [{"date": r.date_str, "verdict": r.verdict} for r in rows],
    }


def _by_video(session: Session, model: type[Any], ids: list[str]) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = {i: [] for i in ids}
    query = sa.select(model).where(model.video_id.in_(ids)).order_by(model.video_id,
                                                                     model.date_str)
    for row in session.scalars(query):
        grouped[row.video_id].append(row)
    return grouped


def performance_by_video(session: Session,
                         video_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Latest values and trend per video; see the module docstring for the shape."""
    ids = list(dict.fromkeys(video_ids))
    if not ids:
        return {}
    reach = _by_video(session, VideoReachDailyRow, ids)
    retention = _by_video(session, VideoRetentionDailyRow, ids)
    verdicts = _by_video(session, VideoVerdictDailyRow, ids)
    return {i: {"reach": _reach(reach[i]), "retention": _retention(retention[i]),
                "verdict": _verdict(verdicts[i])} for i in ids}
