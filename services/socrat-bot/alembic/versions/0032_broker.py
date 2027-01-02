"""Require a quiescent cutover, never discard outstanding obligations."""

import sqlalchemy as sa

from alembic import op

revision = "0032_broker"
down_revision = "0031_telegram"


def upgrade():
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        conn.execute(
            sa.text(
                "LOCK TABLE amqp_inbox, telegram_jobs, telegram_results, telegram_attempts IN ACCESS EXCLUSIVE MODE NOWAIT"
            )
        )
    for table, condition in (
        ("telegram_jobs", "state NOT IN ('sent','skipped','failed')"),
        ("telegram_results", "1=1"),
        ("telegram_attempts", "finished IS NULL"),
        ("amqp_inbox", "state='waiting'"),
    ):
        if conn.scalar(sa.text(f"SELECT 1 FROM {table} WHERE {condition} LIMIT 1")):
            raise RuntimeError(
                f"0032 blocked: stop old writers, drain and reconcile {table} before upgrade"
            )
    op.add_column(
        "wishlist_receipts", sa.Column("message_id", sa.BigInteger, nullable=True)
    )
    for table in ("telegram_jobs", "telegram_results", "telegram_attempts"):
        op.drop_table(table)


def downgrade():
    from alembic.script import ScriptDirectory

    conn = op.get_bind()
    if conn.scalar(
        sa.text(
            "SELECT 1 FROM amqp_inbox WHERE state IN ('projected','verified') LIMIT 1"
        )
    ) or conn.scalar(
        sa.text("SELECT 1 FROM wishlist_receipts WHERE message_id IS NOT NULL LIMIT 1")
    ):
        raise RuntimeError("Cannot downgrade active obligations or Wishlist receipts")
    ScriptDirectory.from_config(op.get_context().config).get_revision(
        down_revision
    ).module.transport_tables()
    op.drop_column("wishlist_receipts", "message_id")
