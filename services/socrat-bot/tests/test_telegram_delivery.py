import asyncio
import itertools
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_escalation import store  # noqa: F401

from socrat_bot import amqp_receipts, app, db
from socrat_bot import telegram_policy as tg
from socrat_bot.api_access import admin
from socrat_bot.delivery_admin import Control, change

pytestmark = pytest.mark.usefixtures("store")


@pytest.fixture
def now(monkeypatch):
    value = [10000.0]
    monkeypatch.setattr(tg, "clock", lambda _: value[0])
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "42:test-only")
    return value


def test_shared_budget_and_asap_reserve(now):
    for i in range(15):
        if i >= 12:
            assert tg.reserve("42", -1, 3, "low") > 0
        assert not tg.reserve("42", -1, 3 if i < 12 else 1, str(i))
        tg.finish("42", -1, str(i), {"ok": True})
        assert tg.reserve("42", "-1", 0, "b") >= 4
        now[0] += 4
    assert not tg.reserve("42", -1, 1, "urgent")
    assert tg.reserve("42", 7, 0, "interactive") > 0


def test_global_flood_restart_and_half_open(now, monkeypatch):
    for i in range(5):
        assert tg.reserve("42", 9, 1, str(i)) == 0
        tg.finish(
            "42", 9, str(i), {"error_code": 429, "parameters": {"retry_after": 37}}
        )
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "42:rotated")
        wait = tg.reserve(tg.bot_id(), -200, 0, "b")
        assert wait >= 38
        now[0] += wait + 0.1
        if i >= 2:
            assert tg.reserve("42", 9, 5, "mail", True) > 0
    assert wait >= 900
    assert tg.reserve("42", 1, 0, "probe") == 0
    now[0] += 2
    assert tg.reserve("42", 2, 0, "other") > 0
    tg.finish("42", 1, "probe", {"ok": True})
    assert tg.reserve("42", 2, 0, "other") == 0


def test_admin_no_bypass_or_secrets(now, monkeypatch):
    client = TestClient(app.api)
    monkeypatch.setitem(app.api.dependency_overrides, admin, lambda: None)
    control = {"scope": "all", "paused": True, "reason": "incident"}
    url = "/admin/delivery/control"
    assert client.post(url, json=control).status_code == 403
    assert client.post(url, json=control, headers={"X-Bot-Admin": "1"}).is_success
    assert tg.reserve("42", 1, 0, "x") >= 60
    tg.finish("42", 1, "x", {"error_code": 429, "parameters": {"retry_after": 420}})
    change(Control(scope="all", paused=False, reason="resume"))
    assert tg.reserve("42", 1, 0, "x") > 420
    assert (
        "socrat_telegram_rate_limited_total 1"
        in client.get("/internal/telegram-metrics").text
    )
    assert "test-only" not in client.get("/admin/delivery").text


def test_critical_one_extra_attempt(now, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: now[0])
    with db.session() as s:
        assert amqp_receipts.begin(s, "CPU", 1, 10, "first")
        assert not amqp_receipts.begin(s, "CPU", 1, 10, "early", critical=True)
        now[0] += 61
        assert not amqp_receipts.begin(s, "CPU", 1, 10, "ordinary")
        assert amqp_receipts.begin(s, "CPU", 1, 10, "second", critical=True)
        now[0] += 61
        assert not amqp_receipts.begin(s, "CPU", 1, 10, "third", critical=True)


def test_parallel_replicas_one_winner(now, request):
    if request.getfixturevalue("store") != "postgres":
        pytest.skip("requires PostgreSQL locks")
    gate = Barrier(3)

    def run(i):
        gate.wait(timeout=10)
        return tg.reserve("42", i + 1, 1, str(i))

    with ThreadPoolExecutor(3) as pool:
        waits = list(pool.map(run, range(3)))
    assert waits.count(0) == 1


def test_webhook_identity_and_retention(now):
    key = tg.start_update(33)
    assert key and not tg.start_update(33)
    tg.finish_update(key, False)
    with db.session() as s:
        assert s.scalar(select(tg.updates.c.state)) == "done"
    assert not tg.start_update(33)


def test_guarded_transport(now):
    calls = []

    async def emulate(url, **kwargs):
        calls.append(url)
        return httpx.Response(
            429, json={"error_code": 429, "parameters": {"retry_after": 90}}
        )

    asyncio.run(tg.request(emulate, "test", json={"chat_id": 9}))
    with pytest.raises(tg.Deferred):
        asyncio.run(tg.request(emulate, "test", json={"chat_id": 10}))
    assert len(calls) == 1


def test_network_paths_have_admission():
    import ast
    from pathlib import Path

    package = Path(tg.__file__).parent
    for path in package.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.AsyncFunctionDef):
                continue
            source = ast.unparse(node)
            if "api.telegram.org" in source:
                assert "tg.request(" in source or "tg.permit(" in source, (
                    path,
                    node.name,
                )
            if "Application.builder(" in source:
                assert "tg.GuardedRequest(" in source


def test_1000_operations_no_burst(now):
    starts = []
    for i in range(1000):
        target = 1 + i % 50
        while wait := tg.reserve("42", target, 3, str(i)):
            now[0] += wait + 0.00001
        starts.append(now[0])
        tg.finish("42", target, str(i), {"ok": True})
        if i == 500:
            now[0] += 7200
    assert min(b - a for a, b in itertools.pairwise(starts)) >= 0.067
    assert min(b - a for a, b in zip(starts, starts[50:], strict=False)) >= 1.2
    assert starts[502] - starts[501] > 0.8


def test_manual_reconcile_edits_instead_of_resending(now):
    from socrat_bot import escalation
    from socrat_bot.delivery_admin import ConfirmCopy, reconcile
    from socrat_bot.models import AlertOutbox, Incident

    with db.session() as s:
        incident = Incident(key="CPU", generation=1, status="firing", level=10)
        s.add(incident)
        s.flush()
        job = escalation.enqueue_card(s, incident, 71, text="CPU")
        row = s.get(AlertOutbox, job)
        row.done, row.failure = True, "uncertain"
        assert amqp_receipts.begin(s, "CPU", 1, 71, "unknown")
    reconcile(
        job,
        ConfirmCopy(
            chat_id=71,
            message_id=77,
            message_kind="text",
            confirmed=True,
            reason="Seen in chat",
        ),
    )
    _, method, body, _ = escalation.prepare_work()
    assert method == "editMessageText" and body["message_id"] == 77


def test_scope_independent_of_priority_and_paused_chat(now):
    change(Control(scope="chat", chat_id=11, paused=True, reason="incident"))
    change(Control(scope="broadcast", paused=True, reason="incident"))
    now[0] += 7200
    assert tg.reserve("42", 11, 0, "held") > 0
    assert tg.reserve("42", 12, 5, "mailing", True) > 0
    assert not tg.reserve("42", 12, 5, "wishlist")
    tg.finish("42", 12, "wishlist", {"ok": True})
    now[0] += 2
    assert not tg.reserve("42", 13, 1, "urgent")
    with pytest.raises(tg.Deferred):
        asyncio.run(tg.request(None, "getChat", params={"chat_id": 11}))


def test_401_and_403_scopes(now):
    tg.finish("42", 11, "one", {"error_code": 403})
    assert tg.reserve("42", 11, 0, "x") >= 60
    assert not tg.reserve("42", 12, 0, "two")
    tg.finish("42", 12, "two", {"error_code": 401})
    now[0] += 900
    assert tg.reserve("42", 13, 0, "third") >= 60


@pytest.mark.parametrize(
    ("case", "outcome"),
    [
        (httpx.ReadTimeout(""), "unknown"),
        (httpx.WriteError(""), "unknown"),
        (httpx.PoolTimeout(""), "not_sent"),
        (httpx.ConnectTimeout(""), "not_sent"),
        (httpx.ConnectError(""), "not_sent"),
        ({"error_code": 503}, "unknown"),
        ({"error_code": 403}, "forbidden"),
        ({"error_code": 429}, "throttled"),
        ({"error_code": 401}, "unauthorized"),
    ],
)
def test_classification(case, outcome):
    assert tg.classify(case) == outcome
    unchanged = {
        "error_code": 400,
        "description": "Bad Request: message is not modified",
    }
    assert tg.classify(unchanged, edit=True) == "accepted"
    assert tg.classify(unchanged) == "rejected"


def test_critical_has_reserved_inflight_capacity(now):
    for i in range(6):
        assert not tg.reserve("42", i + 1, 5, str(i), True)
        now[0] += 1.1
    assert tg.reserve("42", 7, 5, "more", True) > 0
    assert not tg.reserve("42", 7, 1, "urgent")
    now[0] += 1.1
    assert not tg.reserve("42", 8, 0, "interactive")
    now[0] += 1.1
    assert tg.reserve("42", 9, 0, "overflow") > 0


def test_restart_does_not_clear_budget(now):
    assert not tg.reserve("42", 1, 0, "old")
    tg.finish("42", 1, "old", {"ok": True})
    now[0] += 0.12
    tg.warmup()
    assert tg.reserve("42", 2, 0, "new") > 0.85
    tg.finish("42", 2, "new", {"error_code": 429, "parameters": {"retry_after": 75}})
    tg.warmup()
    assert tg.reserve("42", 2, 0, "next") > 75


def test_http_deadline_is_transport_error(now):
    async def timeout(*args, **kwargs):
        raise TimeoutError

    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(tg.request(timeout, "https://example.invalid"))


def test_deferred_username_is_best_effort(now):
    change(Control(scope="all", paused=True, reason="incident"))
    asyncio.run(app._remember_usernames([1]))


def test_uncertainty_review_never_releases_barriers(now):
    from socrat_bot.delivery_admin import Review, metrics, review
    from socrat_bot.models import AlertOutbox, WishlistReceipt

    event = "a" * 32
    with db.session() as s:
        job = AlertOutbox(payload={"kind": "notice"}, done=True, failure="uncertain")
        s.add(job)
        s.add(WishlistReceipt(event_id=event, created=1))
    with db.session() as s:
        assert metrics(s)["uncertain"] == metrics(s)["unconfirmed_wishlist"] == 1
    for kind, value in (("wishlist", event), ("job", job.id.hex)):
        review(Review(kind=kind, identifier=value, reason="verified manually"))
    with db.session() as s:
        assert metrics(s)["uncertain"] == metrics(s)["unconfirmed_wishlist"] == 0
        assert not s.get(WishlistReceipt, event).confirmed
        assert s.get(AlertOutbox, job.id).failure == "uncertain"


def test_concurrent_review_records_one_audit(now):
    from fastapi import HTTPException

    from socrat_bot.delivery_admin import Review, review
    from socrat_bot.models import Audit, WishlistReceipt

    event = "b" * 32
    with db.session() as s:
        if s.bind.dialect.name != "postgresql":
            pytest.skip("requires independent transactions and row locks")
        s.add(WishlistReceipt(event_id=event, created=1))
    start = Barrier(2)

    def acknowledge():
        start.wait(timeout=5)
        try:
            review(Review(kind="wishlist", identifier=event, reason="checked manually"))
        except HTTPException as error:
            return error.status_code
        return 200

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(acknowledge) for _ in range(2)]
        assert sorted(f.result(timeout=10) for f in futures) == [200, 409]
    with db.session() as s:
        assert len(s.scalars(select(Audit).where(Audit.event == "telegram.uncertainty.reviewed")).all()) == 1


def test_private_start_only_clears_automatic_block(now):
    change(Control(scope="chat", chat_id=12, paused=True, reason="incident"))
    for chat in (11, 12):
        tg.finish("42", chat, "one", {"error_code": 403})
        with db.session() as s:
            tg.private_start(s, chat)
    assert tg.reserve("42", 12, 0, "x") >= 60
    assert tg.reserve("42", 11, 0, "x") == 0
