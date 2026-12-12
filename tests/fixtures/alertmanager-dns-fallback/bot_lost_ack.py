"""Run explicitly in the socrat-bot test environment with its tests/ on PYTHONPATH.

The transport is synthetic and the fixture always uses a fresh in-memory SQLite engine.
"""

import asyncio
from datetime import timedelta

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from test_escalation import database, seed, transition

from socrat_bot import escalation
from socrat_bot.models import AlertOutbox, Base, CardDelivery, TelegramCard, utcnow


def test_first_card_lost_ack(monkeypatch, request):
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    request.addfinalizer(engine.dispose)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setattr(
        database, "_Session", sessionmaker(engine, expire_on_commit=False)
    )
    for key, value in {
        "TELEGRAM_BOT_TOKEN": "fixture-only",
        "TELEGRAM_OWNER_ID": "1",
        "ALERT_LEVELS": "10,20",
    }.items():
        monkeypatch.setenv(key, value)
    seed()
    assert transition() == "Escalated"
    with database.session() as db:
        job = next(
            row.id
            for row in db.scalars(select(AlertOutbox))
            if row.payload["chat_id"] == 3 and row.payload["kind"] == "card"
        )
    messages = []

    async def remote_accept(_client, _url, method, body):
        assert method == "sendMessage" and body["chat_id"] == 3
        messages.append(len(messages) + 101)
        if len(messages) == 1:
            raise httpx.ReadTimeout("synthetic acknowledgement lost after acceptance")
        return httpx.Response(
            200, json={"ok": True, "result": {"message_id": messages[-1]}}
        )

    monkeypatch.setattr(escalation, "post_primary", remote_accept)

    async def attempt():
        work = escalation.prepare_work(job)
        assert work is not None
        return await escalation._deliver_work(work)

    assert not asyncio.run(attempt())
    assert messages == [101] and escalation.prepare_work(job) is None
    with database.session() as db:
        db.get(CardDelivery, ("disk", 3)).lease_until = utcnow() - timedelta(seconds=1)
        db.get(AlertOutbox, job).available_at = utcnow() - timedelta(seconds=1)
    assert asyncio.run(attempt())
    assert messages == [101, 102]
    with database.session() as db:
        assert db.get(TelegramCard, ("disk", 3)).message_id == 102
        assert db.get(AlertOutbox, job).done
