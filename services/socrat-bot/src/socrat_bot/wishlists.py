"""Private, signed notifications. Never resolve a person by username or chat input."""

import hmac
import time
from html import escape
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import delete, select
from telegram.error import TelegramError

from . import telegram_policy as tg
from .db import session
from .models import IdentityLink, User, WishlistReceipt

ROOT = Path("/run/notify")
DAY = 86400_000


def now():
    return time.time_ns() // 1_000_000


class Event(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    subject: str = Field(pattern=r"^[a-f0-9]{64}$")
    created: int
    sent: int
    owner: str | None = Field(default=None, min_length=1, max_length=256)
    title: str | None = Field(default=None, min_length=1, max_length=120)


def authenticate(body, signature, *, verified_at=None):
    try:
        secret = (ROOT / "key").read_bytes()
    except OSError:
        raise HTTPException(503, "Unavailable") from None
    if len(secret) < 32 or not hmac.compare_digest(
        hmac.digest(secret, body, "sha256").hex().encode(), signature.encode()
    ):
        raise HTTPException(401, "Unauthorized")
    try:
        event = Event.model_validate_json(body)
    except ValidationError:
        raise HTTPException(400, "Invalid event") from None
    if (
        abs((now() if verified_at is None else verified_at) - event.sent) > 60_000
        or event.created > event.sent
        or bool(event.owner) != bool(event.title)
    ):
        raise HTTPException(400, "Invalid event")
    return event


def prepare(db, event, bot):
    link = db.get(IdentityLink, event.subject, with_for_update=True)
    if (
        not link
        or not link.telegram_id
        or event.created < max(now() - DAY, link.linked_ms)
    ):
        return {"status": "skipped"}
    person = db.scalar(
        select(User).where(User.telegram_id == link.telegram_id).with_for_update()
    )
    if not person:
        return {"status": "skipped"}
    started = person.private_start_ms
    if not started or started > event.created:
        return {"status": "skipped"}
    if not any(row.topic == "wishlists" for row in person.interests):
        person.set_interest("wishlists", True)
    if (
        not person.interested_in("wishlists")
        or (person.wishlist_since_ms or 0) > event.created
    ):
        return {"status": "skipped"}
    if not event.title:
        return {"status": "initialized"}
    receipt = db.get(WishlistReceipt, event.id)
    if receipt:
        if not receipt.confirmed:
            # A second consumer can see the first worker's pre-send barrier.
            # Defer rather than terminalize while that request can still finish.
            if now() - receipt.created < 60_000:
                raise HTTPException(503, "Deferred")
            raise HTTPException(503, "Delivery uncertain")
        return {"status": "duplicate"}
    if bot is None:
        raise HTTPException(503, "Bot unavailable")
    db.execute(
        delete(WishlistReceipt).where(
            WishlistReceipt.confirmed.is_(True),
            WishlistReceipt.created < now() - 2 * DAY,
        )
    )
    db.add(WishlistReceipt(event_id=event.id, created=now()))
    url = "https://wishlist.alchemmist.xyz/" + quote(event.owner, safe="")
    text = f'<a href="{url}">{escape(event.owner)}</a> added a wish: <b>{escape(event.title)}</b>'
    return {
        "chat_id": link.telegram_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }


class Revoked(TelegramError):
    pass


def recheck(event, chat):
    with session() as db:
        link = db.get(IdentityLink, event.subject)
        user = db.scalar(select(User).where(User.telegram_id == chat))
        if (
            not link
            or link.telegram_id != chat
            or link.linked_ms > event.created
            or not user
            or not user.private_start_ms
            or user.private_start_ms > event.created
            or not user.interested_in("wishlists")
            or (user.wishlist_since_ms or 0) > event.created
        ):
            raise Revoked("Delivery consent expired")


async def process(event, bot):
    with session() as db:
        payload = prepare(db, event, bot)
    if "status" in payload:
        return payload
    token = tg.background.set(True)
    guard = tg.before_send.set(lambda: recheck(event, payload["chat_id"]))
    message_id = None
    try:
        sent = await bot.send_message(**payload)
        if type(sent.message_id) is int:
            message_id = sent.message_id
    except Revoked:
        status = "skipped"
    except (TelegramError, httpx.HTTPError, TimeoutError) as exc:
        outcome = tg.classify(exc)
        if outcome == "unknown":
            raise HTTPException(503, "Delivery uncertain") from None
        if outcome != "forbidden":
            with session() as db:
                db.execute(
                    delete(WishlistReceipt).where(WishlistReceipt.event_id == event.id)
                )
            if outcome in ("throttled", "unauthorized"):
                raise HTTPException(503, "Deferred") from None
            if outcome == "not_sent":
                raise HTTPException(503, "Retry later") from None
            raise HTTPException(400, "Rejected") from None
        status = "skipped"
    else:
        status = "sent"
    finally:
        tg.before_send.reset(guard)
        tg.background.reset(token)
    with session() as db:
        receipt = db.get(WishlistReceipt, event.id)
        receipt.confirmed = True
        receipt.message_id = message_id
    return {"status": status}
