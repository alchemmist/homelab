"""Shared, fail-closed Telegram admission. Never hold a transaction over HTTP."""

import asyncio
import json
import os
import random
import time
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import lru_cache

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, Column, Float, String, Table, select, text, update
from telegram.error import BadRequest, Forbidden, InvalidToken, RetryAfter, TimedOut
from telegram.request import HTTPXRequest

from .db import session
from .models import Base

before_send = ContextVar("telegram_eligibility_check", default=None)
background = ContextVar("telegram_background", default=False)
bulk = ContextVar("telegram_bulk", default=False)
updates = Table(
    "telegram_updates",
    Base.metadata,
    Column("key", String(80), primary_key=True),
    Column("started", Float, nullable=False, index=True),
    Column("state", String(16), nullable=False),
)


def start_update(update_id):
    key = f"{bot_id()}:{update_id}"
    with session() as db:
        if db.bind.dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        return db.scalar(
            insert(updates)
            .values(key=key, started=clock(db), state="running")
            .on_conflict_do_nothing()
            .returning(updates.c.key)
        )


def finish_update(key, failed):
    with session() as db:
        db.execute(
            updates.delete().where(
                updates.c.key.in_(
                    select(updates.c.key)
                    .where(
                        updates.c.state == "done",
                        updates.c.started < clock(db) - 7 * 86400,
                    )
                    .limit(10)
                )
            )
        )
        db.execute(
            updates.update()
            .where(updates.c.key == key)
            .values(state="uncertain" if failed else "done")
        )


limits = Table(
    "telegram_limits",
    Base.metadata,
    Column("key", String(128), primary_key=True),
    Column("state", JSON, nullable=False),
)


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    global_ms: int = Field(67, ge=67, le=1000)
    private_ms: int = Field(1200, ge=1200, le=60000)
    group_ms: int = Field(4000, ge=4000, le=60000)
    broadcast_ms: int = Field(334, ge=334, le=60000)
    warmup_seconds: int = Field(120, ge=120, le=3600)


@lru_cache(maxsize=4)
def parse(raw):
    return Policy.model_validate_json(raw)


def policy():
    return parse(os.environ.get("BOT_TELEGRAM_DELIVERY", "{}"))


def bot_id():
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    prefix, sep, _ = token.partition(":")
    if sep and prefix.isdecimal():
        return prefix
    # Opaque test tokens must never be written to the database.
    return "opaque"


def clock(db):
    if db.bind.dialect.name == "postgresql":
        return float(db.scalar(text("select extract(epoch from clock_timestamp())")))
    return time.time()


def locked(db, key):
    if db.bind.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    db.execute(insert(limits).values(key=key, state={}).on_conflict_do_nothing())
    return db.scalar(
        select(limits.c.state).where(limits.c.key == key).with_for_update()
    )


def save(db, key, state):
    db.execute(update(limits).where(limits.c.key == key).values(state=state))


def pause(state, now):
    return max(0, state.get("blocked", 0) - now, 60 if state.get("paused") else 0)


def admit(db, bot, chat, priority, owner, broadcast=False):
    cfg = policy()
    root = locked(db, bot)
    target = f"{bot}:{chat}"
    addr = locked(db, target) if chat else {}
    now = clock(db)
    config = cfg.model_dump()
    if root.get("config", config) != config and now - root.get("last", 0) < 60:
        return 60
    root["config"] = config
    if now - root.get("last", 0) > 300:
        root["warm"] = now
    warm = max(root.get("warm", 0), root.get("blocked", 0))
    rate = min(
        1 + (now - warm) / cfg.warmup_seconds * 14,
        5 if root.get("slow", 0) > now else 15,
    )
    interval = max(cfg.global_ms / 1000, 1 / max(1, rate))
    running = {k: v for k, v in root.get("running", {}).items() if v > now}
    waits = [pause(root, now), pause(addr, now), root.get("last", 0) + interval - now]
    # Reserve two in-flight slots for interactive and urgent operations.
    if len(running) >= (8 if priority <= 1 else 6) or root.get("probe") and running:
        waits.append(0.2)
    if addr.get("forbidden"):
        waits.append(60)
    if broadcast:
        waits.extend(
            [
                root.get("bulk", 0)
                + max(
                    cfg.broadcast_ms / 1000,
                    float(os.getenv("BROADCAST_PAUSE_SECONDS", "0.4")),
                )
                - now,
                root.get("slow", 0) - now,
                60 if root.get("stop_bulk") else 0,
            ]
        )
    if chat:
        group = not str(chat).isdecimal()
        waits.extend(
            [
                0.2 if addr.get("owner") in running else 0,
                addr.get("last", 0)
                + (cfg.group_ms if group else cfg.private_ms) / 1000
                - now,
            ]
        )
        if group:
            history = [x for x in addr.get("history", []) if x[0] > now - 60]
            normal = [t for t, p in history if p >= 2]
            if len(history) >= 15:
                waits.append(history[0][0] + 60 - now)
            if priority >= 2 and len(normal) >= 12:
                waits.append(normal[0] + 60 - now)
            addr["history"] = history + [[now, priority]]
    delay = max(waits)
    if delay > 0:
        return delay
    running[owner] = now + 25
    root.update(last=now, running=running, requests=root.get("requests", 0) + 1)
    if broadcast:
        root["bulk"] = now
    if chat:
        addr.update(last=now, owner=owner, until=now + 25)
        save(db, target, addr)
    save(db, bot, root)
    return 0


def private_start(db, chat):
    key = f"{bot_id()}:{chat}"
    addr = locked(db, key)
    if addr.pop("forbidden", False):
        save(db, key, addr)


def warmup():
    """A starting pod can slow the token down but never reset its budget."""
    with session() as db:
        bot = bot_id()
        root = locked(db, bot)
        root["warm"] = clock(db)
        save(db, bot, root)


def reserve(*args):
    with session() as db:
        return admit(db, *args)


def finish(bot, chat, owner, data):
    with session() as db:
        root = locked(db, bot)
        now = clock(db)
        root.get("running", {}).pop(owner, None)
        code = data.get("error_code", 0)
        if type(code) is not int:
            code = 503
        if code == 429:
            hits = [t for t in root.get("hits", []) if t > now - 600] + [now]
            root["hits"] = hits
            root["limited"] = root.get("limited", 0) + 1
            params = data.get("parameters")
            delay = params.get("retry_after") if isinstance(params, dict) else None
            if type(delay) not in (float, int) or delay <= 0:
                delay = min(900, 60 * 2 ** min(4, len(hits) - 1))
            root["retry_after"] = delay
            if (
                len([t for t in hits if t > now - 300]) >= 3
                or root.get("slow", 0) > now
            ):
                root["slow"] = now + 1800
            if len(hits) >= 5 or root.get("probe"):
                root["probe"] = True
                delay = max(900, delay)
            root["blocked"] = max(
                root.get("blocked", 0), now + delay + random.uniform(1, 3)
            )
        elif code == 401:
            root.update(paused=True, invalid=True)
        elif code == 403 and chat:
            key = f"{bot}:{chat}"
            addr = locked(db, key)
            addr["forbidden"] = True
            save(db, key, addr)
        elif code >= 500:
            failures = [t for t in root.get("errors", []) if t > now - 60] + [now]
            root["errors"] = failures
            if len(failures) >= 5 or root.get("probe"):
                root.update(blocked=max(root.get("blocked", 0), now + 60), probe=True)
        elif data.get("ok") and root.get("blocked", 0) <= now:
            root["probe"] = False
        save(db, bot, root)


class Deferred(httpx.RequestError):
    def __init__(self, delay):
        self.delay = delay
        super().__init__("Telegram admission deferred")


@asynccontextmanager
async def permit(chat=None, priority=0, wait=8, *, broadcast=False):
    bot = bot_id()
    owner = uuid.uuid4().hex
    end = time.monotonic() + wait
    while True:
        delay = await asyncio.to_thread(reserve, bot, chat, priority, owner, broadcast)
        if not delay:
            break
        if time.monotonic() + delay > end:
            raise Deferred(delay)
        await asyncio.sleep(max(0.01, min(1, delay)))
    result = {"error_code": 503, "deadline": asyncio.get_running_loop().time() + 20}
    try:
        yield result
    finally:
        await asyncio.shield(asyncio.to_thread(finish, bot, chat, owner, result))


def transport_window(attempt, limit=20):
    # Never cancel a DB guard in a worker thread: it can commit a send barrier
    # after cancellation. Do not start HTTP on an expired admission either.
    remaining = attempt["deadline"] - asyncio.get_running_loop().time()
    if remaining <= 0:
        attempt["error_code"] = 0
        raise Deferred(1)
    return asyncio.timeout(min(limit, remaining))


def record(result, data, status):
    if not isinstance(data, dict):
        result["error_code"] = status
        return
    code = data.get("error_code")
    if status >= 500 or status in (401, 403, 429) or not isinstance(code, int):
        code = status
    result.update(
        ok=data.get("ok", False), error_code=code, parameters=data.get("parameters")
    )


async def request(fn, url, *, priority=0, broadcast=False, wait=None, **kwargs):
    payload = kwargs.get("json") or kwargs.get("data") or kwargs.get("params") or {}
    async with permit(
        payload.get("chat_id"),
        priority,
        wait if wait is not None else (2 if broadcast else 8),
        broadcast=broadcast,
    ) as result:
        try:
            async with transport_window(result):
                response = await fn(url, **kwargs)
        except TimeoutError as exc:
            raise httpx.ReadTimeout("Telegram request deadline exceeded") from exc
        result["error_code"] = getattr(response, "status_code", 503)
        try:
            record(result, response.json(), getattr(response, "status_code", 200))
        except ValueError:
            if result["error_code"] < 400:
                raise
        return response


def classify(value, status=200, *, edit=False):
    """Classify a Bot API response or transport error, not whether to retry it."""
    if isinstance(value, BaseException):
        if isinstance(value, Deferred):
            return "not_sent"
        if isinstance(value, RetryAfter):
            return "throttled"
        if isinstance(value, InvalidToken):
            return "unauthorized"
        if isinstance(value, Forbidden):
            return "forbidden"
        if isinstance(value, BadRequest):
            return (
                "accepted"
                if edit and "message is not modified" in str(value).lower()
                else "rejected"
            )
        if isinstance(
            value, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
        ) or isinstance(
            value.__cause__,
            (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout),
        ):
            return "not_sent"
        if status < 400:
            return "unknown"
    data = value if isinstance(value, dict) else {}
    code = (
        status
        if status >= 500 or status in (401, 403, 429)
        else data.get("error_code") or status
    )
    if code == 429:
        return "throttled"
    if code == 401:
        return "unauthorized"
    if code == 403:
        return "forbidden"
    if not isinstance(code, int) or code >= 500:
        return "unknown"
    if edit and "message is not modified" in str(data.get("description", "")).lower():
        return "accepted"
    if code >= 400 or data.get("ok") is False:
        return "rejected"
    return "accepted" if data.get("ok") is True else "unknown"


class GuardedRequest(HTTPXRequest):
    async def do_request(self, url, method, request_data=None, **kwargs):
        params = request_data.parameters if request_data else {}
        try:
            async with permit(
                params.get("chat_id"),
                5 if bulk.get() or background.get() else 0,
                broadcast=bulk.get(),
            ) as result:
                guard = before_send.get()
                if guard:
                    result["error_code"] = 0
                    await asyncio.to_thread(guard)
                    result["error_code"] = 503
                async with transport_window(result):
                    status, raw = await super().do_request(
                        url, method, request_data, **kwargs
                    )
                result["error_code"] = status
                record(result, json.loads(raw), status)
                return status, raw
        except TimeoutError as exc:
            raise TimedOut() from exc
        except Deferred as exc:
            raise RetryAfter(int(exc.delay) + 1) from None
