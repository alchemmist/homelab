"""One delivery path for new mailings, recovery and owner catch-up.

The snapshot and the transition to sending commit together. Broadcast.failed
holds one entry per outstanding recipient: an integer for a legacy/definite
rejection, otherwise a tagged record. A committed claim without a receipt is
never permission to send again, even after the mailing lease expires.
"""

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import or_, select, update
from telegram import MessageEntity
from telegram.error import TelegramError

from . import telegram_policy as tg
from .db import session
from .entities import normalize, units
from .models import Broadcast, BroadcastCopy, ResendClaim


def stage(db, row, recipients, group=None):
    """Called under the mailing lock, before releasing the admission transaction."""
    group = group or row.audience_group
    expires = tg.clock(db) + 86400
    pending = dict.fromkeys(recipients)
    results = []
    for item in row.failed or []:
        if isinstance(item, int):
            if item in pending:
                continue
        elif "accepted_untracked" in item:
            pending.pop(item["accepted_untracked"]["chat_id"], None)
        elif "unknown" in item:
            pending.pop(item["unknown"], None)
        elif item.get("skipped") in pending or item.get("not_sent") in pending:
            continue
        results.append(item)
    row.failed = results + [{"pending": chat, "group": group, "expires": expires} for chat in pending]
    row.status = "sending"
    return list(pending)


def pending(row, now):
    return [
        item
        for item in row.failed or []
        if isinstance(item, dict) and "pending" in item and min(item.get("due", 0), item["expires"]) <= now
    ]


def has_pending(row):
    return any(isinstance(i, dict) and "pending" in i for i in row.failed or [])


def available(now):
    return or_(Broadcast.edit_token.is_(None), Broadcast.edit_until < now)


def ready(db):
    """Includes newly scheduled rows and interrupted passes, never a new audience."""
    now = tg.clock(db)
    rows = db.scalars(
        select(Broadcast).where(Broadcast.status == "sending", available(datetime.fromtimestamp(now, UTC)))
    )
    for row in rows:
        due = pending(row, now)
        if due or not has_pending(row):
            yield row.text, [item["pending"] for item in due], row.id


def reserve(identity):
    # Share the existing edit lease. A stalled worker loses its right to claim
    # further chats; an in-flight chat remains fenced by ResendClaim.
    token = str(uuid.uuid4())
    with session() as db:
        now = datetime.fromtimestamp(tg.clock(db), UTC)
        if not db.execute(
            update(Broadcast)
            .where(Broadcast.id == identity, Broadcast.status == "sending", available(now))
            .values(edit_token=token, edit_until=now + timedelta(seconds=60))
        ).rowcount:
            return None
        row = db.get(Broadcast, identity)
        return token, pending(row, now.timestamp())


def eligible(db, row, item):
    from .logic import mailing_members

    group = item["group"]
    if not group or not set(group.split(",")) <= set((row.audience_group or "").split(",")):
        return False
    try:
        query = mailing_members(group, item["pending"])
    except ValueError:
        return False
    return db.scalar(query.exists().select())


def claim(identity, token, item):
    key = identity, item["pending"]
    with session() as db:
        row = db.get(Broadcast, identity, with_for_update=True)
        if row.edit_token != token or row.status != "sending" or item not in row.failed:
            return "lost", None
        now = tg.clock(db)
        row.edit_until = datetime.fromtimestamp(now + 60, UTC)
        if db.get(BroadcastCopy, key):
            return "known", None
        if db.get(ResendClaim, key):
            return "unknown", None
        if now >= item["expires"] or not eligible(db, row, item):
            return "skipped", None
        try:
            entities = normalize(row.text, row.entities)
        except ValueError:
            return "not_sent", None
        if row.photo_id and units(row.text) > 1024:
            return "not_sent", None
        db.add(ResendClaim(broadcast_id=identity, chat_id=item["pending"]))
        return None, (row.text, entities, row.photo_id)


class Revoked(TelegramError):
    """The chat opted out during Telegram admission."""


def recheck(identity, token, item):
    with session() as db:
        row = db.get(Broadcast, identity)
        chat = item["pending"]
        if (
            row.edit_token != token
            or tg.clock(db) >= item["expires"]
            or row.status != "sending"
            or db.get(BroadcastCopy, (identity, chat))
            or not eligible(db, row, item)
        ):
            raise Revoked("Delivery consent expired")


async def send(client, bot, identity, token, item, content):
    chat = item["pending"]

    async def post(url, **kwargs):
        # tg.request can wait for admission. Revalidate *after* that wait.
        await asyncio.to_thread(recheck, identity, token, item)
        return await client.post(url, **kwargs)

    text, entities, photo = content
    guard=tg.before_send.set(lambda:recheck(identity,token,item))
    try:
        if bot is not None:
            native = [MessageEntity.de_json(item, bot) for item in entities]
            if photo:
                message = await bot.send_photo(
                    chat, photo, caption=text, caption_entities=native, parse_mode=None
                )
            else:
                message = await bot.send_message(chat, text, entities=native, parse_mode=None)
            return "accepted", message.message_id, 0
        method = "sendPhoto" if photo else "sendMessage"
        payload = (
            {"chat_id": chat, "photo": photo, "caption": text} if photo else {"chat_id": chat, "text": text}
        )
        if entities:
            payload["caption_entities" if photo else "entities"] = entities
        response = await tg.request(
            post,
            f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}",
            priority=5,
            broadcast=True,
            json=payload,
        )
        try:
            data = response.json()
        except ValueError:
            data = {}
        status = tg.classify(data, response.status_code)
        if status == "accepted":
            return status, data["result"]["message_id"], 0
        params = data.get("parameters") if isinstance(data, dict) else None
        delay = params.get("retry_after", 60) if isinstance(params, dict) else 60
        return status, None, delay
    except Revoked:
        return "skipped", None, 0
    except Exception as exc:  # noqa: BLE001 - malformed/ambiguous replies must keep the claim
        return tg.classify(exc), None, getattr(exc, "delay", getattr(exc, "retry_after", 0))

    finally:
        tg.before_send.reset(guard)


def finalize(identity, token, item, content, status, message_id, delay):
    chat = item["pending"]
    with session() as db:
        row = db.get(Broadcast, identity, with_for_update=True)
        if row.edit_token != token or item not in row.failed:
            # A replacement worker can mark this immutable claim unknown, but
            # cannot resend it. Adopt the late receipt without taking its lease.
            unknown = {"unknown": chat}
            if (
                status != "accepted"
                or (item not in row.failed and unknown not in row.failed)
                or not db.get(ResendClaim, (identity, chat))
                or db.get(BroadcastCopy, (identity, chat))
            ):
                return "lost"
            if unknown in row.failed:
                item = unknown
        if content is not None and status not in ("unknown", "accepted_untracked"):
            db.delete(db.get(ResendClaim, (identity, chat)))
        results = [record for record in row.failed if record != item]
        if status in ("accepted", "accepted_untracked"):
            row.sent += 1
            if status == "accepted":
                text, entities, photo = content
                db.add(
                    BroadcastCopy(
                        broadcast_id=identity,
                        chat_id=chat,
                        message_id=message_id,
                        applied_text=text,
                        applied_entities=entities,
                        applied_photo_id=photo,
                    )
                )
            else:
                results.append({status: {"chat_id": chat, "message_id": message_id}})
        elif status in ("throttled", "unauthorized", "not_sent") and content is not None:
            attempts = item.get("attempts", 0) + int(status == "not_sent" and not delay)
            if attempts >= 6:
                results.append({"not_sent": chat})
            else:
                wait = delay if type(delay) in (float, int) and delay > 0 else 2**attempts
                results.append(dict(item, due=tg.clock(db) + wait, attempts=attempts))
                status = "pending"
        elif status in ("forbidden", "rejected"):
            results.append(chat)
        elif status != "known":
            results.append({status: chat})
        row.failed = results
        return status


def release(identity, token):
    with session() as db:
        row = db.get(Broadcast, identity, with_for_update=True)
        if row.edit_token == token:
            row.edit_token = row.edit_until = None
            if row.status == "sending" and not has_pending(row):
                row.status = "sent"
        return summary(row)


def summary(row):
    entries = [item for item in row.failed or [] if isinstance(item, dict)]
    rejected = [item for item in row.failed or [] if isinstance(item, int)]
    unknown = [item["unknown"] for item in entries if "unknown" in item]
    return {
        "status": row.status,
        "sent": row.sent,
        "failed": rejected + unknown,
        "rejected": rejected,
        "unknown": unknown,
        "untracked": [i["accepted_untracked"] for i in entries if "accepted_untracked" in i],
        "pending": sum("pending" in i for i in entries),
        "skipped": sum("skipped" in i or "not_sent" in i for i in entries),
    }


async def deliver_broadcast(text, recipients, broadcast_id, *, bot=None):
    # Never restage from caller arguments: a delayed callback may be stale.
    del text, recipients
    reservation = await asyncio.to_thread(reserve, broadcast_id)
    if not reservation:
        with session() as db:
            return summary(db.get(Broadcast, broadcast_id))
    token, items = reservation
    bulk_token = tg.bulk.set(True)
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            for item in items:
                status, content = await asyncio.to_thread(claim, broadcast_id, token, item)
                if status == "lost":
                    break
                mid, delay = None, 0
                if content is not None:
                    status, mid, delay = await send(client, bot, broadcast_id, token, item, content)
                    if status == "accepted" and (type(mid) is not int or mid <= 0):
                        status = "unknown"
                try:
                    outcome = await asyncio.to_thread(
                        finalize, broadcast_id, token, item, content, status, mid, delay
                    )
                except Exception:
                    if status != "accepted":
                        raise
                    outcome = await asyncio.to_thread(
                        finalize, broadcast_id, token, item, content, "accepted_untracked", mid, 0
                    )
                if outcome == "lost":
                    break
    finally:
        tg.bulk.reset(bulk_token)
        result = await asyncio.to_thread(release, broadcast_id, token)
    return result
