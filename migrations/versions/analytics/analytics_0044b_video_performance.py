"""analytics schema: per-video daily reach, retention summary and report verdicts

Revision ID: 0044b_video_performance
Revises: 0043_youtube_localizations
Create Date: 2026-11-28

Plan 2026-11-28 step 1.2: the daily channel report's measurements and verdicts become
rows next to ``analytics.video_metrics``, one per video and day, so the channel memory
can read results instead of parsing markdown. New tables only; nothing existing changes.
NULL metric = not measured. The DDL mirrors ``analytics.storage.models``; the unit test
``test_analytics_video_performance`` compares them.
"""

import sqlalchemy as sa
from alembic import op

revision = "0044b_video_performance"
down_revision = "0043_youtube_localizations"
branch_labels = None
depends_on = None

SCHEMA = "analytics"


def _key() -> list[sa.Column]:
    return [
        sa.Column("video_id", sa.String(64), primary_key=True),
        sa.Column("date_str", sa.String(10), primary_key=True),
        sa.Column("channel_id", sa.String(64), nullable=False),
    ]


def _provenance() -> list[sa.Column]:
    return [
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "video_reach_daily",
        *_key(),
        sa.Column("impressions", sa.Integer, nullable=False),
        sa.Column("ctr_ratio", sa.Numeric(asdecimal=True), nullable=False),
        *_provenance(),
        schema=SCHEMA,
    )
    op.create_table(
        "video_retention_daily",
        *_key(),
        sa.Column("window_start", sa.String(10), nullable=False),
        sa.Column("window_end", sa.String(10), nullable=False),
        sa.Column("average_percentage_viewed", sa.Float, nullable=True),
        sa.Column("duration_seconds", sa.Float, nullable=True),
        sa.Column("curve_points", sa.Integer, nullable=True),
        sa.Column("survival_30s_ratio", sa.Float, nullable=True),
        sa.Column("survival_30s_at_seconds", sa.Float, nullable=True),
        *_provenance(),
        schema=SCHEMA,
    )
    op.create_table(
        "video_verdicts_daily",
        *_key(),
        sa.Column("verdict", sa.String(32), nullable=False),
        sa.Column("age_days", sa.Integer, nullable=False),
        sa.Column("impressions", sa.Integer, nullable=True),
        sa.Column("ctr_pct", sa.Float, nullable=True),
        sa.Column("avg_view_minutes", sa.Float, nullable=True),
        sa.Column("first_week_impressions", sa.Integer, nullable=True),
        sa.Column("wti", sa.Float, nullable=True),
        *_provenance(),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("video_verdicts_daily", schema=SCHEMA)
    op.drop_table("video_retention_daily", schema=SCHEMA)
    op.drop_table("video_reach_daily", schema=SCHEMA)
