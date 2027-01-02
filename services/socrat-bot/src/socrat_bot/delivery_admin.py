"""Private metrics and authenticated, audited operator controls."""

from typing import Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Query, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import BigInteger, String, cast, func, select

from . import forum
from . import telegram_policy as tg
from .api_access import admin, mutation
from .db import session
from .graph_jobs import aware
from .logic import audit
from .models import (
    AlertOutbox,
    Audit,
    CardDelivery,
    ResendClaim,
    WishlistReceipt,
    utcnow,
)


class Control(BaseModel, extra="forbid"):
    scope: Literal["all", "broadcast", "chat", "topic"]
    paused: bool
    chat_id: int | None = None
    thread_id: int | None = None
    reason: str = Field(min_length=3, max_length=180)


def change(control: Control):
    with session() as db:
        bot = tg.bot_id()
        key = bot
        if control.scope in ("chat", "topic"):
            if not control.chat_id:
                raise HTTPException(422, "Chat required")
            key = f"{bot}:{control.chat_id}"
        if control.scope == "topic":
            if not control.thread_id or not forum.lookup(
                db, control.chat_id, control.thread_id
            ):
                raise HTTPException(422, "Known topic required")
            key += f":{control.thread_id}"
        state = tg.locked(db, key)
        state["stop_bulk" if control.scope == "broadcast" else "paused"] = (
            control.paused
        )
        if not control.paused and control.scope == "chat":
            state.pop("forbidden", None)
        if not control.paused and control.scope == "all":
            state.update(warm=tg.clock(db), invalid=False)
        tg.save(db, key, state)
        audit(db, "oidc-admin", "telegram.control", control.model_dump())
    return {"ok": True}


def unreviewed(kind, identifier):
    return (
        ~select(Audit.id)
        .where(
            Audit.event == "telegram.uncertainty.reviewed",
            Audit.detail["kind"].as_string() == kind,
            Audit.detail["identifier"].as_string() == identifier,
        )
        .exists()
    )


def pending_wishlist(now):
    return select(WishlistReceipt.event_id).where(
        ~WishlistReceipt.confirmed,
        WishlistReceipt.created < int((now - 60) * 1000),
        unreviewed("wishlist", WishlistReceipt.event_id),
    )


def metrics(db):
    root = (
        db.scalar(select(tg.limits.c.state).where(tg.limits.c.key == tg.bot_id())) or {}
    )
    now = tg.clock(db)
    count, oldest, critical = db.execute(
        select(
            func.count(),
            func.min(AlertOutbox.queued_at),
            func.min(AlertOutbox.queued_at).filter(
                AlertOutbox.payload["priority"].as_integer() == 1
            ),
        ).where(AlertOutbox.done.is_(False))
    ).one()

    def age(value):
        return max(0, int((utcnow() - aware(value)).total_seconds())) if value else 0

    return {
        "requests_total": root.get("requests", 0),
        "retry_after_seconds": root.get("retry_after", 0),
        "coalesced": db.scalar(
            select(func.count())
            .select_from(AlertOutbox)
            .where(AlertOutbox.payload["superseded"].as_boolean().is_(True))
        ),
        "rate_limited_total": root.get("limited", 0),
        "cooldown_seconds": max(0, root.get("blocked", 0) - now),
        "circuit_breaker_open": int(root.get("probe", False)),
        "token_invalid": int(root.get("invalid", False)),
        "paused": int(root.get("paused", False)),
        "broadcast_paused": int(
            root.get("stop_bulk", False) or root.get("slow", 0) > now
        ),
        "in_flight": sum(t > now for t in root.get("running", {}).values()),
        "outbox_pending": count,
        "outbox_oldest_seconds": age(oldest),
        "critical_oldest_seconds": age(critical),
        "unconfirmed_wishlist": db.scalar(
            select(func.count()).select_from(pending_wishlist(now).subquery())
        ),
        "mailing_claims": db.scalar(select(func.count()).select_from(ResendClaim)),
        "uncertain": db.scalar(
            select(func.count())
            .select_from(AlertOutbox)
            .where(
                AlertOutbox.failure == "uncertain",
                unreviewed("job", func.replace(cast(AlertOutbox.id, String), "-", "")),
            )
        ),
    }


class ConfirmCopy(BaseModel, extra="forbid"):
    chat_id: int
    thread_id: int | None = None
    message_id: int = Field(gt=0)
    message_kind: Literal["text", "photo"]
    reason: str = Field(min_length=8, max_length=180)
    confirmed: Literal[True]


def reconcile(job: UUID, body: ConfirmCopy):
    """Adopt a verified copy, never send a replacement through the repair API."""
    from . import amqp_receipts, escalation
    from .models import Incident, TelegramCard

    with session() as db:
        row = db.get(AlertOutbox, job)
        if (
            not row
            or row.failure != "uncertain"
            or row.payload["kind"] not in {"card", "spi"}
        ):
            raise HTTPException(409, "Not an uncertain card")
        p = row.payload
        key, chat = p["key"], p["chat_id"]
        target = forum.address(db, chat, True)
        if (
            target["chat_id"] != body.chat_id
            or target.get("message_thread_id") != body.thread_id
        ):
            raise HTTPException(409, "Address mismatch")
        incident = db.get(Incident, key, with_for_update=True)
        state = db.get(CardDelivery, (key, chat), with_for_update=True)
        if (
            not state
            or not incident
            or state.generation != p["generation"]
            or incident.generation != state.generation
            or (
                state.lease_owner
                and (not state.lease_until or aware(state.lease_until) > utcnow())
            )
        ):
            raise HTTPException(409, "Lease or generation mismatch")
        identity = amqp_receipts.identity_for(key, state.generation, chat, -1)
        if not amqp_receipts.barrier(db, identity):
            raise HTTPException(409, "Missing barrier")
        card = db.get(TelegramCard, (key, chat), with_for_update=True)
        if card and card.message_id and card.generation == state.generation:
            if (
                not p.get("replacement_for")
                or p["replacement_for"] != card.message_id
                or body.message_kind != "text"
                or card.message_kind != "photo"
                or card.message_id == body.message_id
            ):
                raise HTTPException(409, "Copy already recorded")
            db.add(
                AlertOutbox(
                    payload={
                        "key": key,
                        "generation": state.generation,
                        "chat_id": chat,
                        "kind": "retire",
                        "message_id": card.message_id,
                        "text": "",
                        "message_kind": "photo",
                    }
                )
            )
            card.graph_capture = None
        if not card:
            card = TelegramCard(key=key, chat_id=chat)
            db.add(card)
        card.message_id, card.message_kind, card.generation = (
            body.message_id,
            body.message_kind,
            state.generation,
        )
        card.status, card.text = incident.status, state.text
        state.message_generation = state.generation
        state.delivered_revision = 0
        state.lease_owner = state.lease_until = None
        # All card revisions at this address share one initial-send barrier.
        related = select(AlertOutbox).where(
            AlertOutbox.failure == "uncertain",
            AlertOutbox.payload["kind"].as_string().in_(["card", "spi"]),
            AlertOutbox.payload["key"].as_string() == key,
            AlertOutbox.payload["generation"].as_integer() == state.generation,
            cast(AlertOutbox.payload["chat_id"].as_string(), BigInteger) == chat,
        )
        # Dispatchers can lock a job before its recipient. Never wait for those
        # locks while holding the recipient, or commit a partial reconciliation.
        for uncertain in db.scalars(related.with_for_update(skip_locked=True)):
            uncertain.done, uncertain.failure = True, None
        if row.failure or db.scalar(related.limit(1)):
            raise HTTPException(409, "Card is being dispatched")
        amqp_receipts.confirm(db, key, state.generation, chat, -1)
        escalation.enqueue_locked_card(db, incident, state, edit_only=True)
        audit(
            db,
            "oidc-admin",
            "telegram.copy.confirmed",
            {"job": str(job), **body.model_dump()},
        )
    return {"ok": True}


class Intervention(BaseModel, extra="forbid"):
    action: Literal["cancel", "retry"]
    reason: str = Field(min_length=3, max_length=180)


class Review(BaseModel, extra="forbid"):
    kind: Literal["wishlist", "job"]
    identifier: str = Field(pattern=r"^[0-9a-f]{32}$")
    reason: str = Field(min_length=8, max_length=180)


def review(body: Review):
    # Acknowledging an alarm must never assert delivery or unlock replay.
    with session() as db:
        if body.kind == "wishlist":
            pending = pending_wishlist(tg.clock(db)).where(
                WishlistReceipt.event_id == body.identifier
            )
        else:
            pending = select(AlertOutbox.id).where(
                AlertOutbox.id == UUID(hex=body.identifier),
                AlertOutbox.done,
                AlertOutbox.failure == "uncertain",
                unreviewed("job", body.identifier),
            )
        # READ COMMITTED refreshes the snapshot only on the next statement.
        # A concurrent reviewer can commit an audit while this lock waits.
        if not db.scalar(pending.with_for_update()) or not db.scalar(
            select(unreviewed(body.kind, body.identifier))
        ):
            raise HTTPException(409, "Not an outstanding uncertainty")
        audit(db, "oidc-admin", "telegram.uncertainty.reviewed", body.model_dump())
    return {"ok": True}


def install(api):
    api.post(
        "/admin/delivery/review",
        dependencies=[Depends(mutation)],
        include_in_schema=False,
    )(review)

    @api.get("/internal/telegram-metrics", include_in_schema=False)
    def scrape():
        with session() as db:
            return PlainTextResponse(
                "".join(f"socrat_telegram_{k} {v}\n" for k, v in metrics(db).items())
            )

    @api.get("/admin/delivery", dependencies=[Depends(admin)], include_in_schema=False)
    def inspect(
        response: Response,
        offset: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=100),
    ):
        response.headers["Cache-Control"] = "no-store"
        with session() as db:
            queue = []
            page = db.scalars(
                select(AlertOutbox)
                .where((~AlertOutbox.done) | AlertOutbox.failure.is_not(None))
                .order_by(
                    AlertOutbox.done, AlertOutbox.queued_at.desc(), AlertOutbox.id
                )
                .offset(offset)
                .limit(limit + 1)
            ).all()
            for row in page[:limit]:
                queue.append(
                    {
                        "id": row.id,
                        "priority": row.payload.get("priority", 3),
                        "attempts": row.attempts,
                        "available": row.available_at,
                        "failure": row.failure,
                        "done": row.done,
                        **forum.address(db, row.payload["chat_id"], True),
                    }
                )
            return {
                "metrics": metrics(db),
                "cards": queue,
                "wishlist_events": list(
                    db.scalars(
                        pending_wishlist(tg.clock(db))
                        .order_by(WishlistReceipt.created, WishlistReceipt.event_id)
                        .limit(limit)
                    )
                ),
                "next_offset": offset + limit if len(page) > limit else None,
            }

    api.post(
        "/admin/delivery/control",
        dependencies=[Depends(mutation)],
        include_in_schema=False,
    )(change)

    api.post(
        "/admin/delivery/jobs/{job}/confirm",
        dependencies=[Depends(mutation)],
        include_in_schema=False,
    )(reconcile)

    @api.post(
        "/admin/delivery/jobs/{job}",
        dependencies=[Depends(mutation)],
        include_in_schema=False,
    )
    def intervene(job: UUID, body: Intervention):
        with session() as db:
            row = db.get(AlertOutbox, job, with_for_update=True)
            if not row:
                raise HTTPException(404)
            state = db.get(
                CardDelivery,
                (row.payload["key"], row.payload["chat_id"]),
                with_for_update=True,
            )
            if (
                not state
                or state.lease_owner
                or row.failure == "uncertain"
                or (row.done and not row.failure)
            ):
                raise HTTPException(409, "Not safe; reconcile first")
            if body.action == "cancel":
                row.done, row.failure = True, "cancelled"
            else:
                if (
                    not row.done
                    or state.generation != row.payload["generation"]
                    or state.revision != row.payload.get("revision")
                ):
                    raise HTTPException(409, "Not a current stopped job")
                row.done, row.failure, row.attempts, row.available_at = (
                    False,
                    None,
                    0,
                    utcnow(),
                )
            audit(
                db, "oidc-admin", "telegram.job", {"job": str(job), **body.model_dump()}
            )
        return {"ok": True}
