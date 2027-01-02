"""Restart, consent and receipt fencing for Telegram mailings."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select
from telegram.error import RetryAfter
from test_mailing_edit import store as store  # noqa: PLC0414

from socrat_bot import app
from socrat_bot import broadcast_delivery as delivery
from socrat_bot import telegram_policy as tg
from socrat_bot.db import session
from socrat_bot.logic import claim_due_broadcasts, stage_broadcast
from socrat_bot.mailing import edit_mailing
from socrat_bot.models import Broadcast, BroadcastCopy, ResendClaim, User
from socrat_bot.resend import catch_up


@pytest.fixture
def transport(store, monkeypatch):
    now = [datetime.now(UTC).timestamp()]
    monkeypatch.setattr(tg, "clock", lambda db: now[0])
    calls = []
    responses = {}

    async def request(fn, url, *, priority, broadcast, **kwargs):
        assert priority == 5 and broadcast is True
        return await fn(url, **kwargs)

    async def post(client, url, *, json):
        calls.append((url.rsplit("/", 1)[1], json))
        chat = json["chat_id"]
        outcome = responses.get(chat)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome or httpx.Response(
            200, json={"ok": True, "result": {"message_id": chat * 10}}
        )

    monkeypatch.setattr(tg, "request", request)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return SimpleNamespace(calls=calls, responses=responses, now=now)


def member(chat, group="vpn"):
    user = User(telegram_id=chat, role="user", alerts_approved=True)
    user.set_interest(group, True)
    return user


def tick(monkeypatch):
    # Exercise exactly one iteration of the real scheduler after a restart.
    with monkeypatch.context() as patch:
        patch.setattr(
            asyncio, "sleep", AsyncMock(side_effect=[None, asyncio.CancelledError])
        )
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(app._broadcast_loop())


def test_restart_after_claiming_multiple_scheduled_mailing_snapshots(
    transport, monkeypatch
):
    with session() as db:
        db.add_all([member(2), member(3)])
        for text in ("one", "two"):
            db.add(
                Broadcast(
                    text=text,
                    chat_id=1,
                    status="scheduled",
                    send_at=datetime.now(UTC) - timedelta(minutes=2),
                )
            )
        ids = [row.id for row in claim_due_broadcasts(db)]
    assert len(ids) == 2
    token, items = delivery.reserve(ids[0])
    # Simulate a crash after the first claim committed, before the HTTP outcome.
    delivery.claim(ids[0], token, items[0])
    with session() as db:
        db.add(member(4))  # never widen either existing snapshot
    transport.now[0] += 61
    tick(monkeypatch)
    with session() as db:
        first, second = [db.get(Broadcast, identity) for identity in ids]
        assert first.status == second.status == "sent"
        assert (first.sent, second.sent) == (1, 2)
        assert first.failed == [{"unknown": 2}]
        assert db.get(ResendClaim, (first.id, 2))
    assert sorted(body["chat_id"] for _, body in transport.calls) == [2, 3, 3]
    tick(monkeypatch)
    assert len(transport.calls) == 3


def test_delayed_send_rechecks_membership_and_delivers_latest_photo(
    store, transport, monkeypatch
):
    with session() as db:
        db.add_all([member(2), member(3), member(4, "alerts"), member(5)])
        row = db.get(Broadcast, store)
        row.audience_group = "vpn,alerts"
        recipients = stage_broadcast(db, row)
    for chat in (3, 4, 5):
        transport.responses[chat] = httpx.Response(
            429, json={"parameters": {"retry_after": 120}}
        )
    result = asyncio.run(delivery.deliver_broadcast("old", recipients, store))
    assert (
        result["pending"] == 3 and result["sent"] == 1 and result["status"] == "sending"
    )
    with session() as db:
        assert not db.get(ResendClaim, (store, 3))
        db.scalar(select(User).where(User.telegram_id == 4)).alerts_approved = False
        db.scalar(select(User).where(User.telegram_id == 5)).interested_in_vpn = False
        db.add(member(6))
    entities = [{"type": "bold", "offset": 0, "length": 3}]
    assert "Updated 1" in asyncio.run(
        edit_mailing(store, 1, "new", entities, photo_id="image")
    )
    transport.responses.clear()
    transport.calls.clear()
    tick(monkeypatch)
    assert transport.calls == []
    transport.now[0] += 121
    tick(monkeypatch)
    assert transport.calls == [
        (
            "sendPhoto",
            {
                "chat_id": 3,
                "photo": "image",
                "caption": "new",
                "caption_entities": entities,
            },
        )
    ]
    with session() as db:
        row = db.get(Broadcast, store)
        assert row.sent == 2 and row.status == "sent"
        copy = db.get(BroadcastCopy, (store, 3))
        assert (copy.applied_text, copy.applied_entities, copy.applied_photo_id) == (
            "new",
            entities,
            "image",
        )
        assert delivery.summary(row)["skipped"] == 2


def test_revoke_while_waiting_for_telegram_admission(store, transport, monkeypatch):
    with session() as db:
        db.add(member(2))
        stage_broadcast(db, db.get(Broadcast, store))
    admitted = tg.request

    async def revoke(*args, **kwargs):
        with session() as db:
            db.scalar(
                select(User).where(User.telegram_id == 2)
            ).interested_in_vpn = False
        return await admitted(*args, **kwargs)

    monkeypatch.setattr(tg, "request", revoke)
    result = asyncio.run(delivery.deliver_broadcast("old", [2], store))
    assert not transport.calls and result["skipped"] == 1
    with session() as db:
        assert not db.get(ResendClaim, (store, 2))


def test_unknown_rejected_and_untracked_are_distinct(store, transport):
    with session() as db:
        db.add_all([member(2), member(3), member(4), member(5)])
        row = db.get(Broadcast, store)
        row.failed = [{"accepted_untracked": {"chat_id": 5, "message_id": 50}}]
        recipients = stage_broadcast(db, row)
    transport.responses[2] = httpx.ReadTimeout("no response")
    transport.responses[3] = httpx.Response(403, json={"ok": False})
    result = asyncio.run(delivery.deliver_broadcast("old", recipients, store))
    text = app._delivery_notice("Mailing", result)
    assert (
        "Unconfirmed" in text and "Rejected: 3" in text and "Not accepted" not in text
    )
    assert "5/50" in text and "Do not resend" in text
    assert result["unknown"] == [2] and result["rejected"] == [3]
    with session() as db:
        assert db.get(ResendClaim, (store, 2)) and not db.get(ResendClaim, (store, 3))
    bot = SimpleNamespace(
        send_message=AsyncMock(return_value=SimpleNamespace(message_id=80))
    )
    notice = asyncio.run(catch_up(1, "vpn", 1, bot))
    assert [call.args[0] for call in bot.send_message.await_args_list] == [3]
    assert "unconfirmed: 1" in notice and "accepted without receipt: 1" in notice


def test_resend_and_recovery_share_a_single_claim_and_receipt(store, transport):
    with session() as db:
        db.add_all([member(2), member(3)])
        row = db.get(Broadcast, store)
        row.sent = 1
        db.add(
            BroadcastCopy(
                broadcast_id=store, chat_id=2, message_id=20, applied_text="old"
            )
        )

    async def send(chat, text, **kwargs):
        assert tg.bulk.get()
        with session() as db:
            assert db.get(ResendClaim, (store, 3))
            assert not list(delivery.ready(db))
        # A stale ticker (read before the claim) must not send or finalize.
        stale = await delivery.deliver_broadcast("old", [3], store)
        assert stale["sent"] == stale["pending"] == 1
        raise RetryAfter(60)

    bot = SimpleNamespace(send_message=AsyncMock(side_effect=send))
    assert "pending: 1" in asyncio.run(catch_up(1, "vpn", 1, bot))
    transport.now[0] += 61
    with session() as db:
        work = next(delivery.ready(db))
    result = asyncio.run(delivery.deliver_broadcast(*work))
    assert result["sent"] == 2 and result["status"] == "sent"
    asyncio.run(catch_up(1, "vpn", 1, bot))
    assert bot.send_message.await_count == 1
    assert len(transport.calls) == 1
    with session() as db:
        assert db.get(BroadcastCopy, (store, 3)).message_id == 30
        assert not db.get(ResendClaim, (store, 3))
        assert db.get(Broadcast, store).sent == 2


def test_resend_never_uses_another_group_or_a_stale_missing_copy(store, transport):
    with session() as db:
        row = db.get(Broadcast, store)
        row.audience_group = "vpn,alerts"
        row.sent = 1
        db.add(
            BroadcastCopy(
                broadcast_id=store, chat_id=1, message_id=10, applied_text="old"
            )
        )
        db.add_all([member(2), member(3), member(4)])

    async def send(chat, text, **kwargs):
        # Change eligibility and fill another gap after catch_up resolved the audience.
        assert chat == 2
        with session() as db:
            person = db.scalar(select(User).where(User.telegram_id == 3))
            person.interested_in_vpn = False
            person.interested_in_alerts = True
            db.add(
                BroadcastCopy(
                    broadcast_id=store, chat_id=4, message_id=40, applied_text="old"
                )
            )
            db.get(Broadcast, store).sent += 1
        return SimpleNamespace(message_id=20)

    bot = SimpleNamespace(send_message=AsyncMock(side_effect=send))
    asyncio.run(catch_up(1, "vpn", 1, bot))
    assert bot.send_message.await_count == 1
    with session() as db:
        row = db.get(Broadcast, store)
        assert row.sent == 3 and row.status == "sent"
        assert row.failed == [{"skipped": 3}]
        assert db.get(BroadcastCopy, (store, 4)).message_id == 40


def test_resend_ptb_rechecks_after_admission(store, transport, monkeypatch):
    from telegram.request import HTTPXRequest

    with session() as db:
        db.add(member(2))
        stage_broadcast(db, db.get(Broadcast, store))
    post = AsyncMock()
    monkeypatch.setattr(HTTPXRequest, "do_request", post)
    original = tg.reserve

    def admit(*args):
        with session() as db:
            db.scalar(
                select(User).where(User.telegram_id == 2)
            ).interested_in_vpn = False
        return original(*args)

    monkeypatch.setattr(tg, "reserve", admit)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "42:test-only")

    async def send(chat, *args, **kwargs):
        req = tg.GuardedRequest()
        try:
            await req.do_request(
                "test", "POST", SimpleNamespace(parameters={"chat_id": chat})
            )
        finally:
            await req.shutdown()

    result = asyncio.run(
        delivery.deliver_broadcast(
            "old", [2], store, bot=SimpleNamespace(send_message=send)
        )
    )
    assert result["skipped"] == 1
    post.assert_not_awaited()


def test_late_acceptance_replaces_unknown_without_resend(store, transport):
    with session() as db:
        db.add(member(2))
        stage_broadcast(db, db.get(Broadcast, store))
    token, (item,) = delivery.reserve(store)
    _, content = delivery.claim(store, token, item)
    transport.now[0] += 61
    result = asyncio.run(delivery.deliver_broadcast("old", [2], store))
    assert result["unknown"] == [2] and not transport.calls
    assert delivery.finalize(store, token, item, content, "accepted", 88, 0) == "accepted"
    with session() as db:
        assert db.get(BroadcastCopy, (store, 2)).message_id == 88
        assert not db.get(ResendClaim, (store, 2))
        assert not delivery.summary(db.get(Broadcast, store))["unknown"]
