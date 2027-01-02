from alembic import op
from socrat_bot.amqp_tables import inbox, incident, outbox, principal, send

revision = "0030_amqp"
down_revision = "0029_forum"
tables = (principal, inbox, outbox, incident, send)


def upgrade():
    for table in tables:
        table.create(op.get_bind())


def downgrade():
    for table in reversed(tables):
        table.drop(op.get_bind())
