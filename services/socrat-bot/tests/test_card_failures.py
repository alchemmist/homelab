import asyncio
from datetime import timedelta

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_escalation import store  # noqa: F401
from test_media import prepare as prepare_image

from socrat_bot import amqp_receipts, app, escalation, media
from socrat_bot import telegram_policy as tg
from socrat_bot.amqp_tables import send
from socrat_bot.api_access import admin
from socrat_bot.db import session
from socrat_bot.delivery_admin import ConfirmCopy, reconcile
from socrat_bot.models import (
    AlertOutbox,
    CardDelivery,
    ImageDelivery,
    Incident,
    TelegramCard,
    User,
    utcnow,
)

pytestmark = pytest.mark.usefixtures("store")


@pytest.fixture
def clock(monkeypatch):
    now = [10000.0]
    monkeypatch.setattr(tg, "clock", lambda _: now[0])
    return now


def transport(monkeypatch, *results):
    calls = []

    async def post(self, url, **kwargs):
        calls.append(url.rsplit("/", 1)[-1])
        result = results[len(calls) - 1]
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return calls


def initial(*, critical=False, attempts=0, text="CPU"):
    with session() as db:
        db.add(
            User(
                telegram_id=1,
                role="user",
                interested_in_alerts=True,
                alerts_approved=True,
            )
        )
        incident = Incident(key="CPU", generation=1, status="firing", level=10)
        incident.dm_policy = {"severity": "critical" if critical else "warning"}
        db.add(incident)
        job = escalation.enqueue_card(db, incident, 1, text=text)
        row = db.get(AlertOutbox, job)
        row.payload = {**row.payload, "critical": critical}
        row.attempts = attempts
        return job


def expire(job):
    with session() as db:
        past = utcnow() - timedelta(seconds=90)
        db.get(CardDelivery, ("CPU", 1)).lease_until = past
        db.get(AlertOutbox, job).available_at = past
        db.execute(send.update().values(started=past.timestamp()))
        return db.execute(select(send)).one()


def confirm(job, kind="text"):
    return reconcile(
        job,
        ConfirmCopy(
            chat_id=1,
            message_id=77,
            message_kind=kind,
            confirmed=True,
            reason="Seen in Telegram",
        ),
    )


def test_critical_rejection_preserves_first_barrier(monkeypatch, clock):
    calls = transport(
        monkeypatch,
        httpx.ReadTimeout("lost"),
        httpx.Response(
            429,
            json={"ok": False, "error_code": 429, "parameters": {"retry_after": 10}},
        ),
    )
    job = initial(critical=True)
    assert not asyncio.run(escalation.drain_one())
    original = expire(job)
    clock[0] += 61
    assert not asyncio.run(escalation.drain_one())
    with session() as db:
        row = db.get(AlertOutbox, job)
        assert row.done and row.failure == "uncertain"
        assert db.execute(select(send)).one() == original
        for critical in (False, True):
            assert not amqp_receipts.begin(db, "CPU", 1, 1, "third", critical=critical)
    assert not asyncio.run(escalation.drain_one())
    assert calls == ["sendMessage", "sendMessage"]
    assert confirm(job) == {"ok": True}


def test_critical_acceptance_commits_receipt(monkeypatch, clock):
    transport(
        monkeypatch,
        httpx.ReadTimeout("lost"),
        httpx.Response(200, json={"ok": True, "result": {"message_id": 44}}),
    )
    job = initial(critical=True)
    assert not asyncio.run(escalation.drain_one())
    expire(job)
    clock[0] += 61
    assert asyncio.run(escalation.drain_one())
    with session() as db:
        assert db.scalar(select(send)) is None
        assert db.get(TelegramCard, ("CPU", 1)).message_id == 44


@pytest.mark.parametrize("transition", ["resolve", "generation", "revision", "crash"])
def test_stale_send_preserves_uncertainty(monkeypatch, transition):
    transport(monkeypatch, httpx.ReadTimeout("lost"))
    job = initial(critical=True)
    if transition == "crash":
        assert escalation.authorize_http(escalation.prepare_work(job))
    else:
        assert not asyncio.run(escalation.drain_one())
    original = expire(job)
    with session() as db:
        incident = db.get(Incident, "CPU")
        if transition in ("resolve", "crash"):
            incident.status = "resolved"
        elif transition == "generation":
            incident.generation += 1
        else:
            escalation.enqueue_card(db, incident, 1, text="updated")
    assert escalation.prepare_work(job) is None
    with session() as db:
        assert db.get(AlertOutbox, job).failure == "uncertain"
        assert db.execute(select(send)).one() == original


def test_terminal_unknown_only_reconciles_after_lease_expires(monkeypatch):
    transport(monkeypatch, httpx.ReadTimeout("lost"))
    job = initial(attempts=5)
    work = escalation.prepare_work(job)
    assert not asyncio.run(escalation._deliver_work(work))
    with session() as db:
        row = db.get(AlertOutbox, job)
        assert row.done and row.attempts == 6 and row.failure == "uncertain"
    with pytest.raises(HTTPException) as exc:
        confirm(job)
    assert exc.value.status_code == 409
    expire(job)
    confirm(job)
    assert not escalation.finish_work(work, {"result": {"message_id": 99}})
    _, method, body, _ = escalation.prepare_work()
    assert method == "editMessageText" and body["message_id"] == 77


def test_confirm_resolves_only_revisions_sharing_the_barrier():
    job = initial()
    with session() as db:
        row = db.get(AlertOutbox, job)
        row.failure = "uncertain"
        assert amqp_receipts.begin(db, "CPU", 1, 1, "unknown")
        other = AlertOutbox(
            payload={**row.payload, "revision": 2}, done=True, failure="uncertain"
        )
        db.add(other)
        unrelated = [
            AlertOutbox(
                payload={**row.payload, **change}, done=True, failure="uncertain"
            )
            for change in (
                {"kind": "notice"},
                {"generation": 2},
                {"chat_id": 2},
                {"key": "disk"},
            )
        ]
        db.add_all(unrelated)
    confirm(job)
    with session() as db:
        for key in (job, other.id):
            row = db.get(AlertOutbox, key)
            assert row.done and row.failure is None
        assert all(
            db.get(AlertOutbox, row.id).failure == "uncertain" for row in unrelated
        )
        assert db.scalar(select(send)) is None


@pytest.mark.parametrize("overflow", [True, False])
def test_confirm_photo_never_creates_replacement(overflow):
    job = initial(text="x" * (1100 if overflow else 10))
    with session() as db:
        row = db.get(AlertOutbox, job)
        row.done, row.failure = True, "uncertain"
        assert amqp_receipts.begin(db, "CPU", 1, 1, "unknown")
    confirm(job, "photo")
    work = escalation.prepare_work()
    if overflow:
        assert work is None
        assert escalation.prepare_work() is None
    else:
        assert work[1] == "editMessageCaption" and work[2]["message_id"] == 77
    with session() as db:
        assert db.get(TelegramCard, ("CPU", 1)).message_id == 77


@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ReadTimeout],
)
def test_media_retries_only_pre_send_failures(monkeypatch, error, clock):
    prepare_image()
    calls = transport(
        monkeypatch,
        error("failed"),
        httpx.Response(200, json={"ok": True, "result": {"message_id": 93}}),
    )
    assert asyncio.run(media.drain_one())
    ambiguous = error is httpx.ReadTimeout
    with session() as db:
        assert bool(db.scalar(select(send))) == ambiguous
        state = db.get(CardDelivery, ("disk", 1))
        assert bool(state.lease_owner) == ambiguous
        state.lease_until = utcnow() - timedelta(seconds=1)
        db.scalar(select(ImageDelivery)).available_at = state.lease_until
    clock[0] += 61
    asyncio.run(media.drain())
    assert calls == ["sendPhoto"] * (1 if ambiguous else 2)
    with session() as db:
        assert db.scalar(select(ImageDelivery)).message_id == (
            None if ambiguous else 93
        )
        assert bool(db.scalar(select(send))) == ambiguous


def test_admin_pages_active_before_historical_failures(monkeypatch):
    with session() as db:
        past = utcnow() - timedelta(days=1)
        db.add_all(
            AlertOutbox(
                payload={"chat_id": 1}, done=True, failure="forbidden", queued_at=past
            )
            for _ in range(100)
        )
    active = initial()
    monkeypatch.setitem(app.api.dependency_overrides, admin, lambda: None)
    client = TestClient(app.api)
    page = client.get("/admin/delivery").json()
    assert page["metrics"]["outbox_pending"] == 1
    assert page["cards"][0]["id"] == str(active)
    assert page["next_offset"] == 100
    rest = client.get("/admin/delivery?offset=100&limit=1").json()
    assert rest["next_offset"] is None
    assert len({c["id"] for c in page["cards"] + rest["cards"]}) == 101
    assert client.get("/admin/delivery?limit=101").status_code == 422


def test_confirm_lost_replacement_retires_verified_old_photo():
    job = initial()
    with session() as db:
        row = db.get(AlertOutbox, job)
        row.failure = "uncertain"
        row.payload = {**row.payload, "replacement_for": 42, "kind": "spi"}
        db.add(
            TelegramCard(
                key="CPU",
                chat_id=1,
                message_id=42,
                message_kind="photo",
                generation=1,
                text="CPU",
                status="firing",
            )
        )
        assert amqp_receipts.begin(db, "CPU", 1, 1, "original")
    confirm(job)
    with session() as db:
        assert db.get(TelegramCard, ("CPU", 1)).message_id == 77
        jobs = [
            row.payload
            for row in db.scalars(select(AlertOutbox).where(~AlertOutbox.done))
        ]
        assert any(p["kind"] == "retire" and p["message_id"] == 42 for p in jobs)
        assert any(p.get("edit_only") for p in jobs)


def test_critical_retry_tracks_current_generation_and_severity():
    initial()
    with session() as db:
        incident = db.get(Incident, "CPU")
        incident.dm_policy = {"severity": "critical"}
        second = escalation.enqueue_card(db, incident, 1, text="updated")
        assert db.get(AlertOutbox, second).payload["critical"]
        incident.status = "resolved"
        third = escalation.enqueue_card(db, incident, 1, text="closed")
        assert not db.get(AlertOutbox, third).payload["critical"]


def test_expired_admission_after_image_guard_releases_barrier(monkeypatch, clock):
    prepare_image()
    calls = transport(monkeypatch, httpx.Response(200, json={"ok": True}))
    window = media.tg.transport_window

    def expired(attempt, limit):
        attempt["deadline"] = 0
        return window(attempt, limit)

    monkeypatch.setattr(media.tg, "transport_window", expired)
    assert asyncio.run(media.drain_one())
    assert not calls
    with session() as db:
        assert not db.scalar(select(send))
        assert not db.get(CardDelivery, ("disk", 1)).lease_owner


def test_downgrade_after_prepare_blocks_exceptional_send(monkeypatch, clock):
    calls = transport(monkeypatch, httpx.ReadTimeout("lost"))
    job = initial(critical=True)
    assert not asyncio.run(escalation.drain_one())
    expire(job)
    clock[0] += 61
    work = escalation.prepare_work(job)
    with session() as db:
        db.get(Incident, "CPU").dm_policy = {"severity": "warning"}
    assert not asyncio.run(escalation._deliver_work(work))
    assert calls == ["sendMessage"]
