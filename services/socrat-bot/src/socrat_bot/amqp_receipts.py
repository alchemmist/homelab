"""An expired Telegram lease is not proof that sendMessage failed.

Shared delivery code calls begin under the recipient lock. For all incidents,
leave a barrier across process death until the receipt commits or Telegram
explicitly rejects the request. A rejection releases only its own barrier.
"""

import time
from hashlib import sha256

from sqlalchemy import select

from .amqp_tables import incident, send


def identity_for(key, generation, chat, slot):
    digest = sha256(key.encode()).hexdigest()
    return sha256(f"{digest}:{generation}:{chat}:{slot}".encode()).hexdigest()


def barrier(db, identity):
    return db.execute(
        select(send).where(send.c.identity == identity).with_for_update()
    ).first()


def begin(db, key, generation, chat, owner, slot=-1, *, critical=False):
    digest = sha256(key.encode()).hexdigest()
    channel = db.scalar(select(incident.c.channel).where(incident.c.key == digest))
    channel = channel or "local"
    identity = identity_for(key, generation, chat, slot)
    previous = barrier(db, identity)
    if previous:
        if not critical or previous.started + 60 > time.time():
            return False
        from .telegram_policy import locked, save

        name = "critical:" + identity
        if locked(db, name):
            return False
        # The exception consumes the one retry, not the original evidence.
        # Even a definite rejection of this owner says nothing about the first.
        save(db, name, {"retried": time.time(), "owner": str(owner)})
        return True
    db.execute(
        send.insert().values(
            identity=identity, owner=str(owner), started=time.time(), channel=channel
        )
    )
    return True


def release(db, owner):
    return db.execute(send.delete().where(send.c.owner == str(owner))).rowcount


def confirm(db, key, generation, chat, slot):
    """Only a lease-fenced receipt or verified copy resolves the entire identity."""
    identity = identity_for(key, generation, chat, slot)
    db.execute(send.delete().where(send.c.identity == identity))
