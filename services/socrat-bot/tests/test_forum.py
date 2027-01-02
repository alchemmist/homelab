import asyncio
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_escalation import store  # noqa: F401

from socrat_bot import app, db, forum, media
from socrat_bot.api_access import admin
from socrat_bot.delivery import dispatch_jobs, submit_card
from socrat_bot.logic import ensure_user
from socrat_bot.models import AlertOutbox, GraphSnapshot, User

pytestmark = pytest.mark.usefixtures("store")
CHAT = -1001234567890
A = "alerts.ops"
B = "alerts.storage"
CONFIG = {
    "version": 1,
    "destinations": {
        A: {"chat_id": CHAT, "message_thread_id": 22},
        B: {"chat_id": CHAT, "message_thread_id": 33},
    },
    "mode": "forum",
    "default": [A],
    "rules": [{"labels": {"team": "storage"}, "targets": [A, B, A]}],
}
ALERT = {"labels": {"team": "storage", "alertname": "Disk"}, "status": "firing"}


@pytest.fixture
def bot(monkeypatch):

    monkeypatch.setenv("BOT_DESTINATIONS", json.dumps(CONFIG))
    monkeypatch.setenv("TELEGRAM_OWNER_ID", "1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test")

    with db.session() as session:
        ensure_user(session, 1)
    monkeypatch.setitem(app.api.dependency_overrides, admin, lambda: None)
    client = TestClient(app.api)
    calls = []
    errors = []

    async def post(self, url, **kwargs):
        data = kwargs.get("json") or kwargs["data"]
        method = url.split("/")[-1]
        calls.append((method, data))
        if errors:
            error = errors.pop(0)
            return httpx.Response(error["error_code"], json=error)
        return httpx.Response(
            200, json={"ok": True, "result": {"message_id": len(calls)}}
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)

    def grant(**kw):
        response = client.post(
            "/admin/tokens",
            headers={"X-Bot-Admin": "1"},
            json={
                "name": "test",
                "scopes": ["messages:send", "messages:advanced"],
                **kw,
            },
        )
        assert response.status_code == 201, response.text
        return {"Authorization": "Bearer " + response.json()["token"]}

    auth = grant()

    def send(payload, headers=auth):
        return client.post("/api/v1/messages", json=payload, headers=headers)

    return NS(send=send, client=client, grant=grant, calls=calls, errors=errors)


@pytest.mark.usefixtures("spaced_responses")
def test_fanout_spi_graph_and_new_generation(bot, monkeypatch):
    response = bot.send({"chat_id": 1, "alert": ALERT})
    assert response.status_code == 200, response.text
    copies = response.json()["copies"]
    assert copies == [
        {"chat_id": CHAT, "message_id": 1},
        {"chat_id": CHAT, "message_id": 2},
    ]
    assert [data["message_thread_id"] for _, data in bot.calls] == [22, 33]
    key = response.json()["key"]
    monkeypatch.setenv(
        "BOT_DESTINATIONS", json.dumps(dict(CONFIG, rules=[], default=[B]))
    )
    assert bot.send({"chat_id": 1, "alerts": [ALERT]}).json()["copies"] == copies
    with db.session() as session:
        session.add(GraphSnapshot(id="png", png=b"test"))
    _, jobs = submit_card(app.build_alert(ALERT), primary_graph="png")
    asyncio.run(dispatch_jobs(jobs))
    assert [m for m, _ in bot.calls[-2:]] == ["editMessageMedia"] * 2
    auth = bot.grant(scopes=["cards:read", "cards:link", "cards:note"])
    link = {
        "key": key,
        "expected_copies": copies,
        "revision": 1,
        "url": "https://example.org/spi",
    }

    def write(path, body):
        return bot.client.post("/api/v1/cards/" + path, headers=auth, json=body)

    assert write("links", link).json()["updated"] == copies
    assert write("notes", {"key": key, "text": "hello"}).json()["updated"] == copies
    assert (
        bot.send({"chat_id": 1, "alert": dict(ALERT, status="resolved")}).json()[
            "copies"
        ]
        == copies
    )
    for method, body in bot.calls[2:]:
        assert (
            method.startswith("edit")
            and "message_thread_id" not in body
            and int(body["message_id"]) in (1, 2)
        )
    assert bot.send({"chat_id": 1, "alert": ALERT}).json()["copies"] == [
        {"chat_id": CHAT, "message_id": len(bot.calls)}
    ]
    assert bot.calls[-1][1]["message_thread_id"] == 33
    assert write("links", link).status_code == 409


@pytest.mark.usefixtures("spaced_responses")
def test_named_boundaries(bot):
    scoped = bot.grant(destinations=[A], scopes=["messages:send"])
    payload = {"destination": A, "text": "Report"}
    assert bot.send(payload).status_code == 403
    for invalid in [
        dict(payload, destination=B),
        dict(payload, chat_id=1),
        dict(payload, message_thread_id=33),
        dict(payload, alert=ALERT),
        {"chat_id": 1, "text": "hi"},
        {"chat_id": CHAT, "text": "hi"},
    ]:
        assert bot.send(invalid, scoped).status_code in (403, 422)
    assert not bot.calls
    assert bot.send(payload, scoped).status_code == 200
    assert bot.calls[0][1]["text"] == "Report"
    assert bot.calls[0][1]["message_thread_id"] == 22
    assert (
        bot.send(
            {
                "destination": B,
                "card": {"key": "report", "title": "News"},
                "images": [{"mime_type": "image/png", "data_base64": "iVBORw0KGgo="}],
            },
            bot.grant(destinations=[B]),
        ).status_code
        == 200
    )
    asyncio.run(media.drain())
    method, data = bot.calls[-1]
    assert method == "sendPhoto" and data["message_thread_id"] == "33"
    assert json.loads(data["reply_parameters"]) == {
        "message_id": 2,
        "allow_sending_without_reply": False,
    }


@pytest.mark.usefixtures("spaced_responses")
def test_rejections(bot):
    bot.errors.append({"error_code": 400, "description": "TOPIC_CLOSED"})
    assert len(bot.send({"chat_id": 1, "alert": ALERT}).json()["copies"]) == 1
    bot.errors.append({"error_code": 429, "parameters": {"retry_after": 180}})
    assert bot.send({"chat_id": 1, "alert": ALERT}).status_code == 502
    assert len(bot.calls) == 3
    assert "socrat_forum_failed 1" in forum.metrics()
    with db.session() as session:
        assert session.scalar(
            select(AlertOutbox).filter_by(failure="check_topic_or_payload")
        ).done
        assert not session.scalar(
            select(AlertOutbox).filter_by(failure="throttled")
        ).done


@pytest.mark.usefixtures("spaced_responses")
def test_escalate_and_mute(bot, monkeypatch):
    bot.send({"chat_id": 1, "alert": ALERT})
    buttons = bot.calls[0][1]["reply_markup"]["inline_keyboard"]
    mute = buttons[0][0]["callback_data"]
    esc = buttons[-1][0]["callback_data"]

    def press(actor, data, thread=22):
        q = NS(
            data=data,
            from_user=NS(id=actor, username=None),
            answer=AsyncMock(),
            message=NS(
                chat_id=CHAT,
                chat=NS(type="supergroup", is_forum=True),
                is_topic_message=True,
                message_thread_id=thread,
                message_id=1,
            ),
        )
        asyncio.run(app.on_callback(NS(callback_query=q), None))

    silence = AsyncMock(return_value={"status": "silenced"})
    monkeypatch.setattr("socrat_bot.mute_transport.execute", silence)
    press(2, esc)
    press(2, mute)
    press(1, mute, 33)
    assert len(bot.calls) == 2 and not silence.called
    press(1, esc)
    press(1, mute)
    press(1, mute)
    assert silence.await_count == 1
    assert len(bot.calls) == 4
    assert all(body["chat_id"] == CHAT for _, body in bot.calls)
    with db.session() as session:
        assert len(session.scalars(select(User)).all()) == 1


@pytest.mark.usefixtures("spaced_responses")
def test_modes_and_restart(bot, monkeypatch):
    monkeypatch.setenv(
        "BOT_DESTINATIONS", json.dumps(dict(CONFIG, mode="mixed", exclude_dm=[1]))
    )
    with db.session() as session:
        user = ensure_user(session, 2)
        user.alerts_approved = user.interested_in_alerts = True
        user.receive_level = 20
    recipients, jobs = submit_card(app.build_alert(ALERT), labels=ALERT["labels"])
    assert 1 not in recipients and 2 in recipients and len(recipients) == 3
    monkeypatch.delenv("BOT_DESTINATIONS")
    asyncio.run(dispatch_jobs(jobs))
    assert [body["chat_id"] for _, body in bot.calls] == [CHAT, CHAT, 2]
    alert = {"labels": {"alertname": "new"}}
    assert len(bot.send({"chat_id": 1, "alert": alert}).json()["copies"]) == 2
    monkeypatch.setenv("BOT_DESTINATIONS", json.dumps(CONFIG))
    assert {
        c["chat_id"]
        for c in bot.send(
            {"chat_id": 1, "alert": dict(alert, status="resolved")}
        ).json()["copies"]
    } == {1, 2}


def test_shared_budget(bot, monkeypatch):
    with db.session() as session:
        targets = [
            forum.target(session, a) for a in forum.registry().resolve(ALERT["labels"])
        ]
    from socrat_bot import telegram_policy as tg
    monkeypatch.setattr(tg, "clock", lambda _: 10000)
    first, second = [forum.reserve(t, True)[0] for t in targets]
    assert first["message_thread_id"] != second["message_thread_id"]
    assert tg.reserve("bot", first["chat_id"], 3, "a") == 0
    tg.finish("bot", first["chat_id"], "a", {"ok": True})
    assert tg.reserve("bot", second["chat_id"], 3, "b") == 4
    for config in [
        dict(CONFIG, default=[]),
        dict(CONFIG, default=["unknown.name"]),
        dict(CONFIG, version=2),
        dict(
            CONFIG,
            destinations={A: CONFIG["destinations"][A], B: CONFIG["destinations"][A]},
        ),
    ]:
        monkeypatch.setenv("BOT_DESTINATIONS", json.dumps(config))
        with pytest.raises(RuntimeError):
            forum.registry()


def test_discovery_owner_and_grant_restrictions(bot):
    sender = AsyncMock()
    message = NS(
        chat_id=CHAT,
        chat=NS(type="supergroup", is_forum=True),
        is_topic_message=True,
        message_thread_id=22,
        sender_chat=None,
        from_user=NS(id=99),
    )

    def discover():
        asyncio.run(
            app.on_topicid(NS(message=message), NS(bot=NS(send_message=sender)))
        )

    discover()
    sender.assert_not_called()
    message.from_user.id = 1
    message.is_topic_message = False
    discover()
    sender.assert_not_called()
    message.is_topic_message = True
    discover()
    sender.assert_awaited_once_with(
        chat_id=1, text=f"chat_id={CHAT} message_thread_id=22"
    )
    for options in [
        {"destinations": []},
        {"destinations": ["bad.topic"]},
        {"chats": [1], "destinations": [A]},
        {"destinations": [A], "scopes": ["messages:send", "messages:edit"]},
    ]:
        response = bot.client.post(
            "/admin/tokens",
            headers={"X-Bot-Admin": "1"},
            json={"name": "test", "scopes": ["messages:send"], **options},
        )
        assert response.status_code == 422
    assert (
        bot.client.patch(
            "/api/v1/messages/1",
            params={"chat_id": CHAT},
            headers=bot.grant(scopes=["messages:edit"]),
            json={"text": "x"},
        ).status_code
        == 403
    )
    assert not bot.calls


@pytest.mark.usefixtures("spaced_responses")
def test_photo_first_pinned_and_paused(bot, monkeypatch):
    with db.session() as session:
        session.add(GraphSnapshot(id="initial", png=b"test"))
    _, jobs = submit_card(
        app.build_alert(ALERT), labels=ALERT["labels"], primary_graph="initial"
    )
    monkeypatch.setenv("BOT_DESTINATIONS", json.dumps(dict(CONFIG, paused=True)))
    asyncio.run(dispatch_jobs(jobs))
    assert not bot.calls
    from socrat_bot.models import utcnow

    with db.session() as session:
        for job in jobs:
            row = session.get(AlertOutbox, job)
            assert not row.done and not row.attempts
            row.available_at = utcnow()
    monkeypatch.delenv("BOT_DESTINATIONS")
    asyncio.run(dispatch_jobs(jobs))
    assert [
        (method, body["chat_id"], body["message_thread_id"])
        for method, body in bot.calls
    ] == [("sendPhoto", str(CHAT), "22"), ("sendPhoto", str(CHAT), "33")]


@pytest.mark.usefixtures("spaced_responses")
def test_card_labels_and_named_keys_are_separate(bot):
    card = {"key": "disk", "title": "Disk", "labels": {"team": "storage"}}
    assert len(bot.send({"chat_id": 1, "card": card}).json()["copies"]) == 2
    for name in (A, B):
        grant = bot.grant(destinations=[name])
        receipt = bot.send({"destination": name, "card": card}, grant).json()
        assert len(receipt["copies"]) == 1
        assert bot.calls[-1][0] == "sendMessage"
        assert (
            bot.calls[-1][1]["message_thread_id"]
            == CONFIG["destinations"][name]["message_thread_id"]
        )
        assert not bot.calls[-1][1]["reply_markup"]["inline_keyboard"]
    assert (
        bot.send({"destination": A, "card": card}, bot.grant(destinations=[A])).json()[
            "id"
        ]
        == 3
    )
    assert bot.calls[-1][0] == "editMessageText"
    assert bot.calls[-1][1]["message_id"] == 3


def test_topic_pause_isolated_for_sends_and_edits(bot):
    from socrat_bot.delivery_admin import Control, change

    with db.session() as session:
        first, second = [
            forum.target(session, a) for a in forum.registry().resolve(ALERT["labels"])
        ]
    control = Control(scope="topic", chat_id=CHAT, thread_id=22, paused=True, reason="incident")
    change(control)
    for send in (True, False):
        assert forum.reserve(first, send)[1] > 0
        assert forum.reserve(second, send)[1] == 0
    change(control.model_copy(update={"paused": False}))
    assert forum.reserve(first, True)[1] == 0


def test_forum_command_bigint_join(bot):
    from socrat_bot.forum_commands import render

    with db.session() as session:
        forum.target(session, forum.registry().destinations[A])
    assert 'cards: 0' in render(CHAT, {22: A}, 'summary', [])
    assert 'No open' in render(CHAT, {22: A}, 'incidents', [])
