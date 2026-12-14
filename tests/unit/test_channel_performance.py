"""Sub-style scores from YouTube's results (owner 2026-12-04: pick on what performs)."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from plm_platform.channel_memory import VideoMemory
from plm_platform.channel_performance import (
    DOUBLE_DOWN,
    FIRST_WEEK_DAYS,
    MIN_AGE_DAYS,
    PRIOR_VARIANCE,
    WEIGHT,
    MeasuredVideo,
    load_channel_performance,
    score_styles,
    style_bonus,
    thompson_pick,
)

NOW = datetime(2026, 12, 4, tzinfo=UTC)


def _video(video_id: str, subgenre: str | None, wti: float, impressions: int, *,
           age: int = 10, verdict: str = "ok",
           first_week: int | None = None) -> MeasuredVideo:
    return MeasuredVideo(video_id=video_id, subgenre=subgenre, verdict=verdict,
                         age_days=age, impressions=impressions, wti=wti,
                         published_at=NOW - timedelta(days=age),
                         first_week_impressions=first_week)


def test_no_measured_video_changes_nothing() -> None:
    performance = score_styles([])
    assert performance.measured_videos == 0 and not performance.styles
    assert performance.score("x").mean == 0.0
    assert performance.score("x").variance == PRIOR_VARIANCE


def test_a_style_above_the_channel_median_scores_above_zero_and_below_scores_below() -> None:
    performance = score_styles([
        _video("a", "good", 600.0, 1300), _video("b", "bad", 60.0, 1300),
        _video("c", None, 200.0, 1000), _video("d", None, 250.0, 1000),
        _video("e", None, 300.0, 1000)])
    assert performance.median_wti == 250.0
    assert performance.styles["good"].mean > 0.1
    assert performance.styles["bad"].mean < -0.2
    assert performance.styles["good"].ratio > 1.0 > performance.styles["bad"].ratio
    # videos without a sub-style set the median but score no style
    assert set(performance.styles) == {"good", "bad"}


def test_a_style_youtube_barely_shows_scores_below_one_it_shows_widely() -> None:
    """oERP1gTZo_E: 1,410 watch minutes per 1,000 impressions, but from 56 impressions.
    Few impressions are YouTube not showing the style, so it must score below one seen
    1,300 times, and below the channel."""
    base = [_video("c", None, 250.0, 1000), _video("d", None, 250.0, 1000)]
    starved = score_styles([*base, _video("x", "starved", 1410.0, 56)]).styles["starved"]
    shown = score_styles([*base, _video("y", "shown", 500.0, 1300)]).styles["shown"]
    assert starved.mean < 0 < shown.mean


def test_the_channels_numbers_put_retro_synth_last() -> None:
    """Daily report 2026-12-13 (wti, impressions, first-week impressions). Scored on wti
    alone, restrained_retro_future came out top (1.07x); YouTube showed its two videos 25
    and 37 times in their first week against 880-1,281 for the other styles."""
    performance = score_styles([
        _video("sEdY60JjYKA", "restrained_retro_future", 87.8, 41, age=9, first_week=37),
        _video("oERP1gTZo_E", "restrained_retro_future", 889.7, 68, age=27, first_week=25),
        _video("z25d8lDJtd8", "ambient_breakbeat", 75.2, 933, age=15, first_week=880),
        _video("KHF7fxxZaY4", "downtempo_synth", 131.6, 1313, age=20, first_week=1281),
        _video("jCn1eokpryw", None, 313.4, 1314, age=34, first_week=1091),
        _video("4-F_qJAx_Y0", None, 218.6, 652, age=38, first_week=581),
        _video("B-934wtOlQk", None, 331.6, 196, age=39, first_week=14),
        _video("aqTf6gzjsNI", None, 108.7, 46, age=53, first_week=9),
        _video("lPYmaPHPQr4", None, 713.5, 52, age=55, first_week=15)])
    styles = performance.styles
    assert styles["restrained_retro_future"].ratio < 0.87  # "below channel average"
    assert (styles["restrained_retro_future"].mean < styles["ambient_breakbeat"].mean
            < styles["downtempo_synth"].mean)


def test_a_video_in_its_first_week_counts_by_the_share_passed() -> None:
    base = [_video("c", None, 250.0, 1000), _video("d", None, 250.0, 1000)]
    young = score_styles([*base, _video("x", "s", 500.0, 1000, age=MIN_AGE_DAYS)])
    old = score_styles([*base, _video("x", "s", 500.0, 1000, age=FIRST_WEEK_DAYS)])
    assert young.styles["s"].variance > old.styles["s"].variance
    assert 0 < young.styles["s"].mean < old.styles["s"].mean


def test_young_videos_do_not_count() -> None:
    performance = score_styles([_video("a", "new", 10.0, 900, age=MIN_AGE_DAYS - 1)])
    assert performance.measured_videos == 0


def test_double_down_is_read_from_the_newest_video_of_the_style() -> None:
    performance = score_styles([
        _video("old", "s", 100.0, 1000, age=30, verdict="ok"),
        _video("new", "s", 900.0, 1000, age=8, verdict="double_down"),
        _video("o", "t", 200.0, 1000, age=8, verdict="ok")])
    assert performance.double_down == frozenset({"s"})


def test_the_bonus_is_bounded_and_follows_the_score() -> None:
    performance = score_styles([
        _video("a", "good", 2000.0, 5000), _video("b", "bad", 20.0, 5000),
        _video("c", None, 250.0, 1000)])
    totals = {"good": 0.0, "bad": 0.0, "never": 0.0}
    for seed in range(200):
        bonus = style_bonus(performance, ["good", "bad", "never"], random.Random(seed))
        assert all(abs(v) <= WEIGHT for v in bonus.values())
        for k, v in bonus.items():
            totals[k] += v
    assert totals["good"] > totals["never"] > totals["bad"]
    assert math.isclose(totals["never"] / 200, 0.0, abs_tol=0.03)


def test_the_bonus_is_the_same_for_the_same_seed() -> None:
    performance = score_styles([_video("a", "s", 300.0, 900), _video("b", None, 200.0, 900)])
    assert (style_bonus(performance, ["s", "t"], random.Random(7))
            == style_bonus(performance, ["t", "s"], random.Random(7)))


def test_the_loader_joins_verdicts_to_channel_memory_sub_styles() -> None:
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql("attach database ':memory:' as analytics")
        conn.exec_driver_sql(
            "create table analytics.video_verdicts_daily (video_id text, date_str text, "
            "verdict text, age_days integer, impressions integer, wti real, "
            "first_week_impressions integer)")
        for row in (("v1", "2026-12-02", "ok", 9, 1000, 100.0, 900),
                    ("v1", "2026-12-03", "packaging", 10, 1300, 126.0, 1000),
                    ("v2", "2026-12-03", "ok", 20, 1300, 300.0, None),
                    ("v3", "2026-12-03", "low_data", 20, None, None, None)):
            conn.exec_driver_sql(
                "insert into analytics.video_verdicts_daily values (?, ?, ?, ?, ?, ?, ?)",
                row)
        memory = [VideoMemory(state="uploaded", brand_id="b", at=NOW,
                              youtube_video_id="v1", subgenre="downtempo_synth"),
                  VideoMemory(state="in_flight", brand_id="b", at=NOW, subgenre="x")]
        performance = load_channel_performance(conn, brand_id="b", now=NOW, memory=memory)
    assert performance.measured_videos == 2
    assert performance.median_wti == pytest.approx(213.0)
    # v1: 1,000 first-week impressions x 126 / 1,000; v2 has none, so its 1,300 count
    assert performance.median_first_week_minutes == pytest.approx((126.0 + 390.0) / 2)
    style = performance.styles["downtempo_synth"]
    assert style.videos == 1 and style.impressions == 1300 and style.mean < 0


def test_the_loader_is_empty_without_the_analytics_table() -> None:
    engine = sa.create_engine("sqlite://")
    with engine.connect() as conn:
        performance = load_channel_performance(conn, brand_id="b", now=NOW, memory=[])
    assert performance.measured_videos == 0


def test_a_style_clearly_below_the_channel_after_three_settled_videos_is_retired() -> None:
    """Owner 2026-12-14: Automatic stops picking a style that keeps losing."""
    others = [_video(f"o{n}", "good", 100.0, 1000) for n in range(4)]
    weak = [_video(f"w{n}", "weak", 20.0, 300) for n in range(3)]
    performance = score_styles([*others, *weak])
    assert performance.score("weak").settled_videos == 3
    assert performance.retired == frozenset({"weak"})
    # two videos, or one still in its first week: not yet
    assert not score_styles([*others, *weak[:2]]).retired
    young = [*weak[:2], _video("w2", "weak", 20.0, 300, age=5)]
    assert not score_styles([*others, *young]).retired
    # a style the last verdict says to double down on is never retired
    doubled = [*weak[:2], _video("w2", "weak", 20.0, 300, age=8, verdict=DOUBLE_DOWN)]
    assert not score_styles([*others, *doubled]).retired


def test_automatic_skips_a_retired_style_while_another_remains() -> None:
    others = [_video(f"o{n}", "good", 100.0, 1000) for n in range(4)]
    weak = [_video(f"w{n}", "weak", 20.0, 300) for n in range(3)]
    performance = score_styles([*others, *weak])
    picks = {thompson_pick(performance, ["weak", "untried"], random.Random(n))
             for n in range(200)}
    assert picks == {"untried"}
    assert thompson_pick(performance, ["weak"], random.Random(0)) == "weak"
    bonus = style_bonus(performance, ["weak"], random.Random(0))
    assert bonus == {"weak": -WEIGHT}
