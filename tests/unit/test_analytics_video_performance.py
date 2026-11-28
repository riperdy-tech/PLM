"""Plan 1.2: reach, retention summary and daily verdicts stored per video per day.

Fixtures only: the reach rows come from the docs-derived Reporting API CSV and the
retention curve from the docs-derived Analytics result table, served by ``MockHTTP``.
"""
from __future__ import annotations

import importlib.util
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import sqlalchemy as sa
from analytics.evaluation.channel_rules import VideoFacts, evaluate_channel
from analytics.ingestion.youtube_client import RealYouTubeAnalyticsClient
from analytics.ingestion.youtube_reach import ReachRow, parse_reach_csv
from analytics.storage.models import (
    ANALYTICS_METADATA,
    VideoReachDailyRow,
    VideoRetentionDailyRow,
    VideoVerdictDailyRow,
)
from analytics.storage.performance import (
    performance_by_video,
    record_reach_rows,
    record_retention,
    record_verdicts,
    summarize_retention,
)
from sqlalchemy.orm import Session

from tests.support.analytics_db import analytics_db_session
from tests.support.http import MockHTTP
from tests.support.paths import REPO_ROOT
from tests.support.provider_fixtures import enqueue, load

AT = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
CHANNEL = "UC3Ps0F0z8Mw9ftakIcZ1cWA"
MIGRATION = (REPO_ROOT / "migrations" / "versions" / "analytics"
             / "analytics_0044b_video_performance.py")


def _fixture_reach_rows() -> tuple[ReachRow, ...]:
    text = load("youtube_reporting", "reach_csv").text
    assert text is not None
    return parse_reach_csv(text, ctr_unit="ratio")


def _analytics(mock: MockHTTP) -> RealYouTubeAnalyticsClient:
    return RealYouTubeAnalyticsClient(client_id="cid", client_secret="secret",
                                      refresh_token="refresh", http_client=mock.client())


def _count(session: Session, model: type) -> int:
    return session.scalar(sa.select(sa.func.count()).select_from(model)) or 0


# --- the migration -------------------------------------------------------------------


def _migration_tables() -> dict[str, list[sa.Column[object]]]:
    spec = importlib.util.spec_from_file_location("analytics_0044b", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "0044b_video_performance"
    assert module.down_revision == "0043_youtube_localizations"
    op = MagicMock()
    vars(module)["op"] = op
    module.upgrade()
    tables = {}
    for call in op.create_table.call_args_list:
        assert call.kwargs["schema"] == "analytics"
        tables[call.args[0]] = [c for c in call.args[1:] if isinstance(c, sa.Column)]
    module.downgrade()
    assert sorted(c.args[0] for c in op.drop_table.call_args_list) == sorted(tables)
    return tables


def test_the_migration_creates_exactly_the_orm_tables_and_columns() -> None:
    tables = _migration_tables()
    for model in (VideoReachDailyRow, VideoRetentionDailyRow, VideoVerdictDailyRow):
        orm = ANALYTICS_METADATA.tables[f"analytics.{model.__tablename__}"]
        columns = {c.name: c for c in tables[model.__tablename__]}
        assert set(columns) == set(orm.columns.keys()), model.__tablename__
        for name, column in columns.items():
            assert column.nullable == orm.columns[name].nullable, (model.__tablename__, name)
            assert column.primary_key == orm.columns[name].primary_key, (model.__tablename__, name)
    assert len(tables) == 3


# --- retention summary ---------------------------------------------------------------


def test_retention_summary_reads_the_curve_point_nearest_30_seconds(mock_http: MockHTTP) -> None:
    enqueue(mock_http, "youtube_analytics", "oauth_token", "retention")
    curve = _analytics(mock_http).fetch_video_retention(
        video_id="lPYmaPHPQr4", start_date="2026-10-01", end_date="2026-10-28")
    # The fixture's first point is at 1% of the video: 30 s of a 3,000 s video.
    summary = summarize_retention(video_id="lPYmaPHPQr4", window_start=date(2026, 10, 1),
                                  window_end=date(2026, 10, 28), average_percentage_viewed=41.7,
                                  duration_seconds=3000.0, curve=curve)
    assert summary.curve_points == 4
    assert summary.survival_30s_ratio == 1.0 and summary.survival_30s_at_seconds == 30.0
    assert summary.average_percentage_viewed == 41.7


def test_retention_summary_never_invents_survival() -> None:
    empty = summarize_retention(video_id="v", window_start=date(2026, 11, 1),
                                window_end=date(2026, 11, 2), average_percentage_viewed=None,
                                duration_seconds=3000.0, curve=None)
    assert (empty.curve_points, empty.survival_30s_ratio, empty.survival_30s_at_seconds) == (
        None, None, None)
    from analytics.ingestion.youtube_client import YouTubeRetentionPoint, YouTubeRetentionReport
    far = YouTubeRetentionReport("v", "2026-11-01", "2026-11-02",
                                 (YouTubeRetentionPoint(0.5, 0.4, 0.5),))
    summary = summarize_retention(video_id="v", window_start=date(2026, 11, 1),
                                  window_end=date(2026, 11, 2), average_percentage_viewed=None,
                                  duration_seconds=3000.0, curve=far)
    assert summary.curve_points == 1 and summary.survival_30s_ratio is None
    no_length = summarize_retention(video_id="v", window_start=date(2026, 11, 1),
                                    window_end=date(2026, 11, 2), average_percentage_viewed=None,
                                    duration_seconds=None, curve=far)
    assert no_length.survival_30s_ratio is None


# --- writers -------------------------------------------------------------------------


def test_reach_rows_are_stored_once_per_video_and_day() -> None:
    rows = _fixture_reach_rows()
    with analytics_db_session() as session:
        assert record_reach_rows(session, rows, observed_at=AT) == 2
        # A later current revision of the same day replaces the value, never duplicates it.
        revised = (ReachRow(date(2026, 10, 1), CHANNEL, "lPYmaPHPQr4", 1600, Decimal("0.05")),)
        record_reach_rows(session, rows[1:] + revised, observed_at=AT)
        assert _count(session, VideoReachDailyRow) == 2
        row = session.get(VideoReachDailyRow, ("lPYmaPHPQr4", "2026-10-01"))
        assert row is not None
        assert (row.impressions, row.ctr_ratio, row.source) == (
            1600, Decimal("0.05"), "youtube_reporting_reach")


def test_retention_and_verdict_rows_are_idempotent_and_keep_unknowns_null() -> None:
    summary = summarize_retention(video_id="v1", window_start=date(2026, 11, 20),
                                  window_end=date(2026, 11, 27), average_percentage_viewed=None,
                                  duration_seconds=None, curve=None)
    facts = [VideoFacts("v1", "t1", 8, None, None, None, None)]
    with analytics_db_session() as session:
        for _ in range(2):
            record_retention(session, summary, channel_id=CHANNEL, day=date(2026, 11, 28),
                             observed_at=AT)
            record_verdicts(session, facts, evaluate_channel(facts), channel_id=CHANNEL,
                            day=date(2026, 11, 28), observed_at=AT)
        assert _count(session, VideoRetentionDailyRow) == 1
        assert _count(session, VideoVerdictDailyRow) == 1
        retention = session.get(VideoRetentionDailyRow, ("v1", "2026-11-28"))
        assert retention is not None
        assert retention.average_percentage_viewed is None and retention.curve_points is None
        verdict = session.get(VideoVerdictDailyRow, ("v1", "2026-11-28"))
        assert verdict is not None
        assert (verdict.verdict, verdict.impressions, verdict.ctr_pct, verdict.wti,
                verdict.source) == ("no_baseline", None, None, None, "channel_rules")


# --- the read API --------------------------------------------------------------------


def _seed(session: Session) -> None:
    rows = [ReachRow(date(2026, 11, d), CHANNEL, "v1", 100, Decimal("0.04")) for d in range(1, 15)]
    rows[-1] = ReachRow(date(2026, 11, 14), CHANNEL, "v1", 300, Decimal("0.08"))
    record_reach_rows(session, rows, observed_at=AT)
    for day, pct in ((date(2026, 11, 13), 30.0), (date(2026, 11, 14), 35.5)):
        record_retention(session, summarize_retention(
            video_id="v1", window_start=date(2026, 11, 1), window_end=day,
            average_percentage_viewed=pct, duration_seconds=None, curve=None),
            channel_id=CHANNEL, day=day, observed_at=AT)
    for day, impressions in ((date(2026, 11, 13), 500), (date(2026, 11, 14), 2000)):
        facts = [VideoFacts("v1", "t", 13, impressions, 4.0, 10.0, 700)]
        record_verdicts(session, facts, evaluate_channel(facts), channel_id=CHANNEL, day=day,
                        observed_at=AT)


def test_performance_by_video_returns_latest_and_trend() -> None:
    with analytics_db_session() as session:
        _seed(session)
        result = performance_by_video(session, ["v1", "never"])
    assert result["never"] == {"reach": None, "retention": None, "verdict": None}
    reach = result["v1"]["reach"]
    assert reach["days"] == 14 and reach["first_date"] == "2026-11-01"
    assert reach["last_date"] == "2026-11-14" and reach["impressions"] == 1600
    # Impression-weighted: (13 x 100 x 4% + 300 x 8%) / 1,600.
    assert reach["ctr_pct"] == 4.75
    assert reach["last_7_days"] == {"impressions": 900, "ctr_pct": 5.333}
    assert reach["previous_7_days"] == {"impressions": 700, "ctr_pct": 4.0}
    retention = result["v1"]["retention"]
    assert retention["latest"]["date"] == "2026-11-14"
    assert retention["latest"]["average_percentage_viewed"] == 35.5
    assert [p["average_percentage_viewed"] for p in retention["trend"]] == [30.0, 35.5]
    verdict = result["v1"]["verdict"]
    assert verdict["latest"]["date"] == "2026-11-14"
    assert verdict["latest"]["verdict"] == "no_baseline"
    assert verdict["latest"]["impressions"] == 2000
    assert [h["date"] for h in verdict["history"]] == ["2026-11-13", "2026-11-14"]


def test_performance_by_video_with_no_ids_reads_nothing() -> None:
    with analytics_db_session() as session:
        assert performance_by_video(session, []) == {}


def test_the_daily_report_stores_reach_retention_and_verdicts(mock_http: MockHTTP) -> None:
    from scripts.channel_daily_report import collect_facts, store_report

    enqueue(mock_http, "youtube_analytics", "oauth_token", "metrics_video", "retention")

    class Data:
        def list_recent_uploads(self, **_: object) -> list[dict[str, str]]:
            return [{"video_id": "lPYmaPHPQr4", "title": "t",
                     "published_at": "2026-10-01T18:00:00Z"}]

        def get_video(self, video_id: str) -> dict[str, object]:
            return {"status": {"privacyStatus": "public"}, "contentDetails": {"duration": "PT50M"}}

    rows = _fixture_reach_rows()
    retention: dict[str, object] = {}
    day = date(2026, 10, 29)
    facts = collect_facts(Data(), _analytics(mock_http), rows, channel_id=CHANNEL,  # type: ignore[arg-type]
                          today=day, limit=1, retention_out=retention)  # type: ignore[arg-type]
    verdicts = evaluate_channel(facts)
    with analytics_db_session() as session:
        for _ in range(2):  # a rerun on the same day stores nothing twice
            store_report(session, rows=rows, facts=facts, verdicts=verdicts,
                         retention=retention, channel_id=CHANNEL, day=day,  # type: ignore[arg-type]
                         observed_at=AT)
        assert _count(session, VideoReachDailyRow) == 2
        assert _count(session, VideoVerdictDailyRow) == 1
        stored = session.get(VideoRetentionDailyRow, ("lPYmaPHPQr4", "2026-10-29"))
        assert stored is not None
        assert (stored.window_start, stored.window_end) == ("2026-10-01", "2026-10-28")
        assert stored.average_percentage_viewed == 41.7 and stored.duration_seconds == 3000.0
        assert (stored.survival_30s_ratio, stored.survival_30s_at_seconds) == (1.0, 30.0)
        assert stored.source == "youtube_analytics"


def test_a_window_without_rows_is_unknown_not_zero() -> None:
    with analytics_db_session() as session:
        record_reach_rows(session, [ReachRow(date(2026, 11, 14), CHANNEL, "v", 0, Decimal(0))],
                          observed_at=AT)
        reach = performance_by_video(session, ["v"])["v"]["reach"]
    assert reach["impressions"] == 0 and reach["ctr_pct"] is None
    assert reach["previous_7_days"] == {"impressions": None, "ctr_pct": None}
