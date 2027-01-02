"""Immutable forum addresses; existing delivery keys remain DM IDs."""

import sqlalchemy as sa

from alembic import op

revision = "0029_forum"
down_revision = "0028_identity_links"


def upgrade():
    op.create_table(
        "forum_targets",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("chat", sa.BigInteger, nullable=False),
        sa.Column("thread", sa.BigInteger, nullable=False),
        sa.UniqueConstraint("chat", "thread"),
    )
    op.create_table(
        "forum_budget",
        sa.Column("chat", sa.BigInteger, primary_key=True),
        sa.Column("history", sa.JSON, nullable=False),
        sa.Column("blocked", sa.Float, nullable=False),
    )
    for table, field in [("incidents", "dm_policy"), ("api_grants", "destinations")]:
        op.add_column(table, sa.Column(field, sa.JSON))
    op.add_column(
        "image_deliveries",
        sa.Column("failures", sa.Integer, nullable=False, server_default="0"),
    )
    op.add_column("image_deliveries", sa.Column("failed_revision", sa.String(64)))
    op.add_column("alert_outbox", sa.Column("queued_at", sa.DateTime(timezone=True)))
    op.execute("UPDATE alert_outbox SET queued_at=available_at WHERE NOT done")
    op.add_column("alert_outbox", sa.Column("failure", sa.String(32)))


def downgrade():
    if op.get_bind().scalar(
        sa.text("SELECT count(*) FROM forum_targets")
    ) or op.get_bind().scalar(
        sa.text("SELECT count(*) FROM api_grants WHERE destinations IS NOT NULL")
    ):
        raise RuntimeError("Cannot discard forum addresses or grant restrictions")
    for table, field in [
        ("alert_outbox", "queued_at"),
        ("alert_outbox", "failure"),
        ("image_deliveries", "failed_revision"),
        ("image_deliveries", "failures"),
        ("api_grants", "destinations"),
        ("incidents", "dm_policy"),
    ]:
        op.drop_column(table, field)
    op.drop_table("forum_budget")
    op.drop_table("forum_targets")
