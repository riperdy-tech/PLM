"""Store measured per-song audio features (variety plan 1.3).

Revision ID: 0044c_song_audio_features
Revises: 0043_youtube_localizations
Create Date: 2026-11-28

CODE ONLY. Apply solely to a separately approved target (``plm migrate
--approved-backup``). One row per recording SHA-256 and extractor version; rows are
measurements that can be taken again from the stored audio, so downgrade drops them.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0044c_song_audio_features"
down_revision = "0043_youtube_localizations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "song_audio_features",
        sa.Column("sha256", sa.String(64), primary_key=True),
        sa.Column("extractor_version", sa.String(32), primary_key=True),
        sa.Column("features_json", sa.JSON, nullable=False),
        sa.Column("measured_by", sa.String(32), nullable=False),
        sa.Column("measured_at", sa.DateTime(timezone=True), nullable=False),
        schema="media",
    )


def downgrade() -> None:
    op.drop_table("song_audio_features", schema="media")
