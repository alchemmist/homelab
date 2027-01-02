"""Frozen copy of the pre-cutover PR schema (156863a)."""

import sqlalchemy as sa

from alembic import op

revision = "0031_telegram"
down_revision = "0030_amqp"


def upgrade():
    transport_tables()
    op.create_table(
        "telegram_limits",
        sa.Column("key", sa.String(128), primary_key=True),
        sa.Column("state", sa.JSON, nullable=False),
    )
    op.create_table(
        "telegram_updates",
        sa.Column("key", sa.String(80), primary_key=True),
        sa.Column("started", sa.Float, index=True, nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
    )


def transport_tables():
    op.create_table(
        "telegram_attempts",
        sa.Column("owner", sa.String(64), primary_key=True),
        sa.Column("bot", sa.String(80), nullable=False, index=True),
        sa.Column("started", sa.Float, nullable=False, index=True),
        sa.Column("finished", sa.Float),
        sa.Column("priority", sa.String(2), nullable=False),
        sa.Column("status", sa.String(8), nullable=False),
    )
    op.create_table(
        "telegram_results",
        sa.Column("channel", sa.String(24), primary_key=True),
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("deadline", sa.Float, index=True, nullable=False),
        sa.Column("links", sa.JSON, nullable=False),
    )
    op.create_table(
        "telegram_jobs",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("state", sa.String(16), index=True, nullable=False),
        sa.Column("created", sa.Float, nullable=False),
        sa.Column("due", sa.Float, index=True, nullable=False),
        sa.Column("expires", sa.Float, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("owner", sa.String(32)),
        sa.Column("intent", sa.JSON, nullable=False),
    )


def downgrade():
    for suffix in ("updates", "jobs", "results", "limits", "attempts"):
        op.drop_table("telegram_" + suffix)
