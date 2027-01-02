"""ACK after durable result or confirmed broker retry. Never replay mutations."""

import asyncio
import inspect
import json
import random
import time
from collections import Counter
from hashlib import sha256
from weakref import WeakValueDictionary

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError

from .amqp_contract import LIMIT, POLICY, authorize, encode, prepare, timestamp
from .amqp_tables import inbox, incident, outbox, send
from .db import session
from .logic import audit

stats = Counter()
READ = {"getCard", "listCards"}


def result(d, status, code=None, data=None):
    obj = {"v": 1, "id": d["id"], "op": d["op"], "ok": code is None, "status": status}
    if code:
        obj["error"] = {"code": code}
    else:
        obj["data"] = data
    raw = encode(obj)
    if len(raw) > LIMIT:
        return result(d, 413, "result_too_large")
    return raw.decode()


def enqueue(db, ch, raw):
    db.execute(outbox.insert().values(channel=ch, result=raw, created=time.time()))


def try_lock(db, name):
    if db.bind.dialect.name != "postgresql":
        return True
    key = int.from_bytes(sha256(name.encode()).digest()[:8], signed=True)
    return db.scalar(text("select pg_try_advisory_xact_lock(:k)"), {"k": key})


# Bound concurrency by broker prefetch. A local duplicate can await the first
# without holding an advisory lock, transaction or checked-out connection.
_commands = WeakValueDictionary()


class RetryOnBroker(Exception):
    """Only for a verified Wishlist notification with no possible side effect."""


def reserve(ch, d, where):
    digest = sha256(encode(d)).hexdigest()
    with session() as db:
        if db.bind.dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        db.execute(
            insert(inbox)
            .values(
                channel=ch,
                id=d["id"],
                op=d["op"],
                started=time.time(),
                digest=digest,
                state="ready",
                attempts=0,
            )
            .on_conflict_do_nothing()
        )
        row = db.execute(select(inbox).where(where).with_for_update()).one()
        if row.digest != digest:
            stats[ch, "conflict"] += 1
            enqueue(db, ch, result(d, 409, "conflict"))
            return None
        if row.state == "done":
            stats[ch, "duplicate"] += 1
            allowed = authorize(ch, d["op"])
            raw = row.result if time.time() - row.started < 86400 else None
            raw = raw or result(d, 410, "result_expired")
            if not allowed:
                raw = result(d, 403, "forbidden")
            enqueue(db, ch, raw)
            return None
        return row


def order_incident(db, ch, d, call):
    if d["op"] == "postMessage":
        key = sha256(call.key.encode()).hexdigest()
        pred = incident.c.key == key
        old = db.execute(select(incident).where(pred)).first()
        issued = timestamp(d["issued_at"])
        if old and (
            issued < old.issued
            or old.resolved
            and not call.resolved
            and (issued == old.issued or "/spi/" in call.key)
        ):
            raise HTTPException(409)
        query = (
            incident.update().where(pred) if old else incident.insert().values(key=key)
        )
        db.execute(query.values(channel=ch, issued=issued, resolved=call.resolved))


async def execute(ch, d, where, row):
    from .amqp_delivery import check, commit

    if row.state == "executing":
        return result(d, 503, "uncertain")
    info = json.loads(row.result) if row.state == "projected" else None
    verified_at = int(row.started * 1000) if row.state == "verified" else None
    n = row.attempts
    while True:
        if info is not None:
            # Only this unacked command waits. Background projection also serves
            # HTTP, escalations and retries; no separate receipt scanner.
            raw = await asyncio.to_thread(check, d, info)
            if raw is not None:
                return raw
            await asyncio.sleep(0.5)
            continue
        if n >= 5:
            return result(d, 503, "exhausted")
        n += 1
        try:
            grant = authorize(ch, d["op"])
            if not grant:
                return result(d, 403, "forbidden")
            if timestamp(d["expires_at"]) <= time.time():
                return result(d, 410, "expired")
            call = prepare(
                d,
                grant,
                verified_at=verified_at,
            )
            stats[ch, "attempts"] += 1
            if d["op"] == "wishlistNotify":
                verified_at = int(row.started * 1000)
                with session() as db:
                    db.execute(
                        inbox.update()
                        .where(where, inbox.c.state != "done")
                        .values(state="verified")
                    )
            if d["op"] not in READ and d["op"] != "wishlistNotify":
                info = await asyncio.to_thread(commit, ch, d, call, where)
                if info is None:
                    return None
                continue
            async with asyncio.timeout(30):
                if inspect.iscoroutinefunction(call.fn):
                    data = await call.fn(*call.args)
                else:
                    data = await asyncio.to_thread(call.fn, *call.args)
            if isinstance(data, JSONResponse):
                if not 200 <= data.status_code < 300:
                    raise HTTPException(data.status_code)
                return result(d, data.status_code, data=json.loads(data.body))
            return result(d, 200, data=data)
        except HTTPException as e:
            if d["op"] == "wishlistNotify":
                if e.detail == "Delivery uncertain":
                    return result(d, 503, "uncertain")
                if e.detail in ("Deferred", "Bot unavailable"):
                    raise RetryOnBroker from None
            if e.status_code < 500:
                return result(
                    d,
                    e.status_code,
                    {
                        401: "unauthorized",
                        403: "forbidden",
                        404: "not_found",
                        409: "conflict",
                    }.get(e.status_code, "invalid_request"),
                )
        except (ValueError, TypeError, RecursionError, DataError, IntegrityError):
            return result(d, 422, "invalid_request")
        except SQLAlchemyError:
            raise
        except Exception:  # noqa: BLE001 - do not expose payloads
            stats[ch, "failures"] += 1
        with session() as db:
            db.execute(
                inbox.update()
                .where(where, inbox.c.state.in_(["ready", "verified"]))
                .values(attempts=n)
            )
        if n < 5:
            await asyncio.sleep(random.uniform(0.5, 1) * 2**n)


async def process(ch, d):
    from .amqp_delivery import terminal

    start = time.monotonic()
    where = (inbox.c.channel == ch) & (inbox.c.id == d["id"])
    async with _commands.setdefault((ch, d["id"]), asyncio.Lock()):
        row = reserve(ch, d, where)
        if not row:
            return
        raw = await execute(ch, d, where, row)
        if raw is None:
            return
        with session() as db:
            current = db.execute(select(inbox).where(where).with_for_update()).one()
            if current.state == "done":
                enqueue(db, ch, current.result)
            else:
                if (
                    current.state == "projected"
                    and row.state != "projected"
                    and json.loads(raw)["status"] in (403, 410)
                ):
                    raise RuntimeError("Concurrent projection; redeliver")
                db.execute(
                    inbox.update()
                    .where(where)
                    .values(attempts=max(1, current.attempts))
                )
                terminal(db, ch, d, raw)
        stats[ch, "latency_seconds_sum"] += time.monotonic() - start
        code = json.loads(raw).get("error", {}).get("code")
        if code:
            stats[ch, "denied" if code == "forbidden" else code] += 1


def recover(ch):
    # Normal recovery uses the unacked delivery. If even that is lost on the
    # single-node broker, surface interrupted effects without replaying them.
    with session() as db:
        if not try_lock(db, "channel:" + ch):
            return
        abandoned = select(inbox).where(
            inbox.c.channel == ch,
            (
                (inbox.c.state.in_(["executing", "ready", "projected"]))
                & (inbox.c.started < time.time() - 300)
            )
            | (
                (inbox.c.state == "verified")
                & (inbox.c.started < time.time() - 86400 - 300)
            ),
        )
        for row in db.execute(abandoned.with_for_update(skip_locked=True)):
            if row.state == "projected":
                from .amqp_delivery import response

                raw = response(db, row._mapping, json.loads(row.result))
                if raw is None:
                    continue
            elif row.state in ("executing", "verified"):
                raw = result(row._mapping, 503, "uncertain")
                stats[ch, "uncertain"] += 1
            elif time.time() - row.started > 86500:
                raw = result(row._mapping, 410, "expired")
            else:
                continue
            db.execute(
                inbox.update()
                .where(inbox.c.channel == ch, inbox.c.id == row.id)
                .values(state="done", result=raw)
            )
            enqueue(db, ch, raw)
            audit(db, ch, "amqp.recovered", {"id": row.id, "op": row.op})


def prune():
    for ch in POLICY:
        recover(ch)
    with session() as db:
        now = time.time()
        db.execute(
            inbox.update()
            .where(
                inbox.c.state == "done",
                inbox.c.started < now - 86400,
                inbox.c.result.is_not(None),
            )
            .values(result=None)
        )
        for seq, raw in db.execute(
            select(outbox.c.seq, outbox.c.result).where(
                outbox.c.created < now - 86400, outbox.c.result.contains('"ok":true')
            )
        ):
            db.execute(
                outbox.update()
                .where(outbox.c.seq == seq)
                .values(result=result(json.loads(raw), 410, "result_expired"))
            )
        db.execute(
            inbox.delete().where(
                inbox.c.started < now - 30 * 86400, inbox.c.state == "done"
            )
        )


def metrics():
    lines = []
    with session() as db:
        for ch in POLICY:
            count, oldest = db.execute(
                select(func.count(), func.min(outbox.c.created)).where(
                    outbox.c.channel == ch
                )
            ).one()
            values = {
                name: stats[ch, name]
                for name in [
                    "up",
                    "disconnects",
                    "failures",
                    "intake",
                    "ack",
                    "poison",
                    "denied",
                    "duplicate",
                    "conflict",
                    "attempts",
                    "terminal",
                    "uncertain",
                    "latency_seconds_sum",
                ]
            }
            values.update(
                quarantined=db.scalar(
                    select(func.count())
                    .select_from(send)
                    .where(send.c.channel == ch, send.c.started < time.time() - 120)
                ),
                pending=count,
                oldest_seconds=time.time() - oldest if oldest else 0,
            )
            lines.extend(
                f'socrat_amqp_{k}{{channel="{ch}"}} {v}\n' for k, v in values.items()
            )
    return "".join(lines)
