"""platform: remove the cost ledger and its spending cap

Revision ID: 0045_drop_cost_ledger
Revises: 0044c_song_audio_features
Create Date: 2026-12-04

CODE ONLY. Apply solely to a separately approved target (``plm migrate
--approved-backup``). ADR-0046: the owner no longer uses the spending cap, so the
external-write guard has no budget step and ``ops.budget_entries``,
``ops.budget_ceilings`` and ``ops.budget_rates`` (``0027``) are dropped. Their rows are
kept only in the approved backup taken before this upgrade; downgrade recreates the
tables empty.
"""

import sqlalchemy as sa
from alembic import op

revision = "0045_drop_cost_ledger"
down_revision = "0044c_song_audio_features"
branch_labels = None
depends_on = None

SCHEMA = "ops"
AMOUNT = sa.Numeric(20, 6)

DROPS = ('"ops"."budget_entries"', '"ops"."budget_ceilings"', '"ops"."budget_rates"')
"""The tables this revision drops (``plm_platform.migration_rollout`` checks they are gone
instead of checking their rows are unchanged)."""


def upgrade() -> None:
    op.drop_index("ix_budget_entries_status", table_name="budget_entries", schema=SCHEMA)
    op.drop_index(
        "ix_budget_entries_capability_ceiling_id", table_name="budget_entries", schema=SCHEMA
    )
    op.drop_index("ix_budget_entries_ceiling_id", table_name="budget_entries", schema=SCHEMA)
    op.drop_table("budget_entries", schema=SCHEMA)
    op.drop_table("budget_rates", schema=SCHEMA)
    op.drop_table("budget_ceilings", schema=SCHEMA)


def downgrade() -> None:
    op.create_table(
        "budget_ceilings",
        sa.Column("ceiling_id", sa.String(200), primary_key=True),
        sa.Column("scope", sa.String(160), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("amount", AMOUNT, nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("set_by", sa.String(128), nullable=False),
        sa.Column("set_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reference", sa.String(256), nullable=True),
        sa.UniqueConstraint("scope", "period_start", name="uq_budget_ceilings_scope_period"),
        sa.CheckConstraint("amount >= 0", name="ck_budget_ceilings_amount_non_negative"),
        sa.CheckConstraint("period_end > period_start", name="ck_budget_ceilings_period"),
        schema=SCHEMA,
    )
    op.create_table(
        "budget_rates",
        sa.Column("capability", sa.String(128), primary_key=True),
        sa.Column("effective_from", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("amount", AMOUNT, nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("set_by", sa.String(128), nullable=False),
        sa.Column("set_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reference", sa.String(256), nullable=True),
        sa.CheckConstraint("amount >= 0", name="ck_budget_rates_amount_non_negative"),
        schema=SCHEMA,
    )
    op.create_table(
        "budget_entries",
        sa.Column("entry_id", sa.String(64), primary_key=True),
        sa.Column("capability", sa.String(128), nullable=False),
        sa.Column("idempotency_key", sa.String(256), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column(
            "ceiling_id", sa.String(200),
            sa.ForeignKey(f"{SCHEMA}.budget_ceilings.ceiling_id"), nullable=False,
        ),
        sa.Column(
            "capability_ceiling_id", sa.String(200),
            sa.ForeignKey(f"{SCHEMA}.budget_ceilings.ceiling_id"), nullable=True,
        ),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("reserved_amount", AMOUNT, nullable=False),
        sa.Column("estimate_source", sa.String(16), nullable=False),
        sa.Column("original_amount", AMOUNT, nullable=False),
        sa.Column("original_currency", sa.String(3), nullable=False),
        sa.Column("fx_rate_id", sa.String(200), nullable=True),
        sa.Column("actual_amount", AMOUNT, nullable=True),
        sa.Column("actual_basis", sa.String(32), nullable=True),
        sa.Column("reserved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settle_reason", sa.String(128), nullable=True),
        sa.UniqueConstraint(
            "capability", "idempotency_key", name="uq_budget_entries_capability_key"
        ),
        sa.CheckConstraint(
            "status IN ('reserved', 'committed', 'released')", name="ck_budget_entries_status"
        ),
        sa.CheckConstraint(
            "reserved_amount >= 0", name="ck_budget_entries_reserved_non_negative"
        ),
        sa.CheckConstraint(
            "actual_amount IS NULL OR actual_amount >= 0",
            name="ck_budget_entries_actual_non_negative",
        ),
        sa.CheckConstraint(
            "status <> 'committed' OR actual_amount IS NOT NULL",
            name="ck_budget_entries_committed_has_actual",
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_budget_entries_ceiling_id", "budget_entries", ["ceiling_id"], schema=SCHEMA
    )
    op.create_index(
        "ix_budget_entries_capability_ceiling_id", "budget_entries",
        ["capability_ceiling_id"], schema=SCHEMA,
    )
    op.create_index("ix_budget_entries_status", "budget_entries", ["status"], schema=SCHEMA)
