"""Frozen v1 tables shared with additive migration 0030."""

from sqlalchemy import Boolean, Float, Integer, String, Table, Text
from sqlalchemy import Column as C

from .models import Base

principal = Table(
    "amqp_principal",
    Base.metadata,
    C("channel", String(24), primary_key=True),
    C("scopes", Text, nullable=False),
    C("expires", Float, nullable=False),
)
inbox = Table(
    "amqp_inbox",
    Base.metadata,
    C("channel", String(24), primary_key=True),
    C("id", String(36), primary_key=True),
    C("digest", String(64), nullable=False),
    C("op", String(64)),
    C("started", Float, nullable=False, index=True),
    C("attempts", Integer, nullable=False),
    C("state", String(20), nullable=False),
    C("result", Text),
)
outbox = Table(
    "amqp_outbox",
    Base.metadata,
    C("seq", Integer, primary_key=True),
    C("channel", String(24), index=True, nullable=False),
    C("created", Float, nullable=False),
    C("result", Text, nullable=False),
)
incident = Table(
    "amqp_incident",
    Base.metadata,
    C("key", String(64), primary_key=True),
    C("channel", String(24), nullable=False),
    C("issued", Float, nullable=False),
    C("resolved", Boolean, nullable=False),
)

# Receipt barriers for non-idempotent Telegram sends (not edits).
send = Table(
    "amqp_send",
    Base.metadata,
    C("identity", String(64), primary_key=True),
    C("owner", String(36), nullable=False, index=True),
    C("channel", String(24), nullable=False),
    C("started", Float, nullable=False),
)
