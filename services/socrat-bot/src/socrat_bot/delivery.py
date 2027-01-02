"""All alert-card writers publish desired revisions, then use the same durable dispatcher."""

import asyncio
import html
import time
import uuid
from contextlib import nullcontext
from dataclasses import replace

from sqlalchemy import BigInteger, cast, select

from socrat_bot.cards import (
    add_link,
    add_note,
    mute_actions,
    render_card,
    replace_note,
    replace_spi_link,
)
from socrat_bot.db import session
from socrat_bot.escalation import (
    _deliver_work,
    delivery_state,
    enqueue_card,
    enqueue_locked_card,
    marker,
    prepare_work,
    route,
)
from socrat_bot.logic import create_action
from socrat_bot.models import AlertOutbox, CardDelivery, Incident, TelegramCard

from . import forum


def submit_card(
    card,
    custom_actions=None,
    images=None,
    *,
    metadata=False,
    primary_graph=None,
    labels=None,
    direct=None,
    plain=None,
    plain_link=None,
    transaction=None,
):
    with (nullcontext(transaction) if transaction is not None else session()) as db:
        recipients = route(db, card.key, card.firing, labels, direct, placeholder=False)
        incident = db.get(Incident, card.key)
        severity=str((labels or {}).get("severity", "")).lower()
        if labels is not None:
            incident.dm_policy={**(incident.dm_policy or {}),"severity":severity}
        if primary_graph:
            from socrat_bot.models import GraphSnapshot
            snapshot = db.get(GraphSnapshot, primary_graph)
            if snapshot is not None:
                from socrat_bot.models import GraphJob
                job = db.scalar(select(GraphJob).where(GraphJob.id == primary_graph).with_for_update())
                if job is not None and job.generation is None:
                    job.generation = incident.generation
                if job is None or (job.generation == incident.generation
                                   and job.payload.get("status") == incident.status):
                    incident.graph_capture, incident.graph_generation = primary_graph, incident.generation
        from socrat_bot.media import publish

        publish(db, incident, images)
        card = replace(card, status=incident.status)
        jobs = []
        for chat_id in recipients:
            state = delivery_state(db, card.key, chat_id, incident.generation)
            # Route resets new-generation content; annotations intentionally survive.
            text = html.escape(plain) if plain is not None else render_card(card)
            if plain is not None and plain_link:
                text = f'<a href="{html.escape(plain_link, quote=True)}">{text}</a>'
            if state.spi_url:
                text = add_link(text, state.spi_url, state.spi_label or "SPI")
            if state.note:
                text = add_note(text, state.note)
            if card.firing and state.text and "<i>" in state.text:
                text += "\n\n" + state.text[state.text.rfind("<i>") :]
            incoming = (
                []
                if direct
                else (None if forum.topic(chat_id) else custom_actions)
                or mute_actions(card, incident.generation, chat_id)
            )
            specs = []
            for item in incoming if card.firing else []:
                payload = dict(item.get("payload") or {})
                if item["type"] == "alert.silence":
                    payload.update(card=text, key=card.key)
                identity = item.get("idempotency_key") or str(uuid.uuid4())
                if forum.topic(chat_id):
                    # Do not truncate a long episode key at the target suffix.
                    digest = uuid.uuid5(
                        uuid.NAMESPACE_URL, repr((card.key, payload["minutes"]))
                    )
                    identity = f"forum:g{incident.generation}:{chat_id}:{digest}"
                action = create_action(
                    db,
                    type_=item["type"],
                    payload=payload,
                    chat_id=chat_id,
                    idempotency_key=identity,
                    refresh=True,
                )
                specs.append(
                    {
                        "text": item.get("label") or action.type,
                        "callback_data": f"act:{action.id}",
                        "row": int(item.get("row") or 0),
                    }
                )
            # Concurrent publishers of the same projection share one receipt.
            job = None
            if state.text == text and state.buttons == specs and not primary_graph:
                job = db.scalar(select(AlertOutbox.id).where(
                    AlertOutbox.done.is_(False),
                    AlertOutbox.payload["kind"].as_string() == "card",
                    AlertOutbox.payload["key"].as_string() == card.key,
                    cast(AlertOutbox.payload["chat_id"].as_string(), BigInteger) == chat_id,
                    AlertOutbox.payload["generation"].as_integer() == incident.generation,
                    AlertOutbox.payload["revision"].as_integer() == state.revision,
                ).limit(1))
            if not job:
                state.buttons = specs
                job = enqueue_card(db, incident, chat_id, text=text)
            # A dispatcher may hold the job while waiting for this card. Keep
            # sharing the receipt, but only reprioritize an unlocked job.
            if labels is not None and (row := db.scalar(
                select(AlertOutbox).where(
                    AlertOutbox.id == job, AlertOutbox.done.is_(False)
                ).with_for_update(skip_locked=True)
            )) is not None:
                urgent=card.firing and severity in ('critical','asap')
                row.payload={**row.payload,'critical':card.firing and severity=='critical',
                    'priority':1 if urgent or incident.history else 3 if card.firing else 2}
            jobs.append(job)
        if metadata:
            import hashlib

            snapshot = {"generation": incident.generation, "revisions": {
                slot: hashlib.sha256(image.decoded()).hexdigest()
                for slot, image in enumerate(images or [])}}
            return recipients, jobs, snapshot
        return recipients, jobs


def annotate_card(
    key,
    *,
    url=None,
    label="SPI",
    note=None,
    mute=None,
    replacement=None,
    chat_id=None,
    expected_generation=None,
    preferred_chat=None,
    transaction=None,
):
    """Desired-state mutation commits before HTTP and cannot lose a concurrent writer."""
    with (nullcontext(transaction) if transaction is not None else session()) as db:
        incident = db.scalar(
            select(Incident).where(Incident.key == key).with_for_update()
        )
        if not incident:
            raise LookupError("card not found")
        if (
            expected_generation is not None
            and incident.generation != expected_generation
        ):
            raise ValueError("stale card generation")
        states = list(
            db.scalars(
                select(CardDelivery)
                .where(
                    CardDelivery.key == key,
                    CardDelivery.generation == incident.generation,
                )
                .order_by(CardDelivery.chat_id)
                .with_for_update()
            )
        )
        # Lazy adoption also supports existing cards created before migration/tests.
        if not states:
            for card in db.scalars(
                select(TelegramCard).where(
                    TelegramCard.key == key,
                    TelegramCard.generation == incident.generation,
                )
            ):
                states.append(
                    delivery_state(db, key, card.chat_id, incident.generation)
                )
        if not states:
            raise LookupError("card not found")
        if not any(s.text for s in states):
            raise ValueError("card text is not stored yet")
        # Locks above retain canonical ordering. Prioritize only after acquisition.
        if preferred_chat is not None:
            states.sort(key=lambda state: state.chat_id != preferred_chat)
        applied_cards = {card.chat_id: card for card in db.scalars(
            select(TelegramCard).where(TelegramCard.key == key)
        )}
        jobs = []
        for state in states:
            if chat_id is not None and state.chat_id != chat_id:
                continue
            if not state.text:
                continue
            text = state.text
            if replacement is not None:
                text = html.escape(replacement)
                if state.spi_url:
                    text = add_link(text, state.spi_url, state.spi_label or "SPI")
                if state.note:
                    text = add_note(text, state.note)
                if "<i>" in state.text:
                    text += "\n\n" + state.text[state.text.rfind("<i>") :]
            if url:
                applied = applied_cards.get(state.chat_id)
                if (
                    applied
                    and applied.desired_link_revision > 0
                    and applied.desired_spi_url != url
                ):
                    raise ValueError("revision required for this card")
                if applied and applied.desired_link_revision == 0:
                    applied.desired_spi_url = url
                text = replace_spi_link(
                    text, state.spi_url, state.spi_label, url, label
                )
                state.spi_url, state.spi_label = url, label
            if note is not None:
                text = replace_note(text, state.note, note)
                state.note = note
            if mute:
                if "<i>" in text:
                    text = text[: text.rfind("<i>")].rstrip()
                text += "\n\n" + mute
            jobs.append(enqueue_locked_card(db, incident, state, text=text,
                                            pressed=bool(mute and state.chat_id == preferred_chat)))
            card = applied_cards.get(state.chat_id)
            if card and card.generation == incident.generation:
                card.text = marker(text, incident)
                card.note = state.note
        return [
            s.chat_id for s in states if chat_id is None or s.chat_id == chat_id
        ], jobs


def _job_done(id_):
    with session() as db:
        return db.get(AlertOutbox, id_).done


async def dispatch_jobs(jobs, *, wait_seconds=25):
    """Synchronous API compatibility; background recovery owns any unfinished work."""
    deadline = time.monotonic() + wait_seconds
    remaining = dict.fromkeys(jobs)  # preserve priority while deduplicating
    while remaining:
        progress = False
        for id_ in list(remaining):
            work = await asyncio.to_thread(prepare_work, id_)
            if work:
                progress = True
                if not await _deliver_work(work):
                    # Do not obscure errors or spin on ambiguous Telegram timeouts.
                    remaining.pop(id_, None)
                    continue
            if await asyncio.to_thread(_job_done, id_):
                remaining.pop(id_, None)
        if remaining and not progress:
            if time.monotonic() >= deadline:
                return
            await asyncio.sleep(0.05)


def terminal_failure(jobs):
    with session() as db:
        return db.scalar(
            select(AlertOutbox.failure)
            .where(
                AlertOutbox.id.in_(jobs),
                AlertOutbox.done.is_(True),
                AlertOutbox.failure.is_not(None),
            )
            .limit(1)
        )


def delivered_copies(key, recipients, jobs=None, *, exact=False):
    with session() as db:
        incident = db.get(Incident, key)
        result = []
        requested = {}
        if jobs is not None:
            for row in db.scalars(select(AlertOutbox).where(AlertOutbox.id.in_(jobs))):
                requested[row.payload["chat_id"]] = max(
                    requested.get(row.payload["chat_id"], 0),
                    row.payload.get("revision", 0),
                )
        for chat_id in recipients:
            card = db.get(TelegramCard, (key, chat_id))
            state = db.get(CardDelivery, (key, chat_id))
            if (
                card
                and card.message_id
                and card.generation == incident.generation
                and state.message_generation == incident.generation
                and (state.delivered_revision == requested.get(chat_id) if exact else state.delivered_revision >= requested.get(chat_id, state.revision))
            ):
                result.append(
                    {**forum.address(db, chat_id), "message_id": card.message_id}
                )
        return result


def publish_spi(key, url, label, revision, expected_copies, *, transaction=None):
    """Accept an immutable desired SPI fence before HTTP; applied metadata stays honest."""
    from fastapi import HTTPException

    if len(label)>32:
        raise HTTPException(422, "SPI label too long")
    from socrat_bot.escalation import insert_once
    from socrat_bot.logic import alert_levels

    with (nullcontext(transaction) if transaction is not None else session()) as db:
        rows = list(
            db.scalars(
                select(TelegramCard)
                .where(TelegramCard.key == key)
                .order_by(TelegramCard.chat_id)
            )
        )
        if not rows:
            raise HTTPException(404, "card not found")
        insert_once(
            db,
            Incident,
            {
                "key": key,
                "generation": max(r.generation for r in rows),
                "level": alert_levels()[-1],
                "status": "resolved"
                if any(r.status == "resolved" for r in rows)
                else "firing",
                "history": [],
            },
        )
        incident = db.scalar(
            select(Incident).where(Incident.key == key).with_for_update()
        )
        states = {
            r.chat_id: delivery_state(db, key, r.chat_id, r.generation) for r in rows
        }
        # A pending first send can materialize another TelegramCard while we wait
        # for ownership rows. Lock all original intents before refreshing copies.
        states.update(
            {
                state.chat_id: state
                for state in db.scalars(
                    select(CardDelivery)
                    .where(CardDelivery.key == key)
                    .order_by(CardDelivery.chat_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            }
        )
        rows = list(
            db.scalars(
                select(TelegramCard)
                .where(TelegramCard.key == key)
                .order_by(TelegramCard.chat_id)
                .execution_options(populate_existing=True)
            )
        )
        # Legacy DM-only callers may explicitly retire a previous keyboard.
        if any(forum.topic(state.chat_id) for state in states.values()):
            rows = [r for r in rows if r.generation == incident.generation]
        if not any(r.text for r in rows):
            raise HTTPException(409, "card text is not stored yet")
        if expected_copies is not None:
            if not expected_copies or len(expected_copies) > 1000:
                raise HTTPException(400, "invalid expected copies")
            expected = set()
            for copy in expected_copies:
                if (
                    type(copy.get("chat_id")) is not int
                    or type(copy.get("message_id")) is not int
                ):
                    raise HTTPException(400, "invalid expected copy")
                expected.add((copy["chat_id"], copy["message_id"]))
            if not expected <= {
                (forum.address(db, r.chat_id)["chat_id"], r.message_id) for r in rows
            }:
                raise HTTPException(409, "card identity changed")
        if revision is None and any(
            r.desired_link_revision > 0 and r.desired_spi_url != url for r in rows
        ):
            raise HTTPException(409, "revision required for this card")
        if revision is not None:
            if revision < 1 or label != "SPI" or not expected_copies:
                raise HTTPException(400, "revision requires expected copies")
            if any(
                max(r.link_revision, r.desired_link_revision) > revision
                or (
                    r.desired_link_revision == revision
                    and r.desired_spi_url not in (None, url)
                )
                for r in rows
            ):
                raise HTTPException(409, "stale link revision")
        jobs, pairs = [], []
        for row in rows:
            state = states[row.chat_id]
            if state.generation != row.generation:
                raise HTTPException(409, "card identity changed")
            if revision is not None:
                row.desired_link_revision, row.desired_spi_url = revision, url
            elif row.desired_link_revision == 0:
                row.desired_spi_url = (
                    url  # legacy unversioned targets still publish before HTTP
                )
            text = state.text or row.text
            if text:
                text = replace_spi_link(
                    text, state.spi_url, state.spi_label, url, label
                )
                text = replace_spi_link(text, row.spi_url, row.spi_label, url, label)
            state.text, state.spi_url, state.spi_label = text, url, label
            state.link_revision = (
                revision
                if revision is not None
                else max(
                    row.desired_link_revision, row.link_revision, state.link_revision
                )
            )
            state.revision += 1
            job = AlertOutbox(
                payload={
                    "key": key,
                    "generation": state.generation,
                    "chat_id": row.chat_id,
                    "kind": "spi",
                    "priority": 4,
                    "message_id": row.message_id,
                    "revision": state.revision,
                }
            )
            db.add(job)
            db.flush()
            jobs.append(job.id)
            pairs.append(
                {**forum.address(db, row.chat_id), "message_id": row.message_id}
            )
        # Original admitted recipients may still await their first main card. A
        # key-wide SPI association must survive their later successful first send.
        for state in db.scalars(
            select(CardDelivery)
            .where(
                CardDelivery.key == key, CardDelivery.generation == incident.generation
            )
            .order_by(CardDelivery.chat_id)
            .with_for_update()
        ):
            if state.chat_id in {row.chat_id for row in rows}:
                continue
            if revision is not None and state.link_revision > revision:
                raise HTTPException(409, "stale link revision")
            text = (
                replace_spi_link(state.text, state.spi_url, state.spi_label, url, label)
                if state.text
                else None
            )
            state.spi_url, state.spi_label = url, label
            if revision is not None:
                state.link_revision = revision
            enqueue_card(db, incident, state.chat_id, text=text)
        return pairs, jobs


def spi_acknowledgements(key, pairs, jobs, url, revision):
    with session() as db:
        requested = {
            (
                forum.address(db, j.payload["chat_id"])["chat_id"],
                j.payload["message_id"],
            ): (j.payload["chat_id"], j.payload["revision"])
            for j in db.scalars(select(AlertOutbox).where(AlertOutbox.id.in_(jobs)))
        }
        updated, pending = [], []
        for pair in pairs:
            target, requested_revision = requested[
                (pair["chat_id"], pair["message_id"])
            ]
            row = db.get(TelegramCard, (key, target))
            state = db.get(CardDelivery, (key, target))
            applied = (
                row
                and row.message_id == pair["message_id"]
                and row.spi_url == url
                and state.spi_url == url
                and row.desired_spi_url in (None, url)
                and state.delivered_revision >= requested_revision
            )
            if revision is not None:
                applied = (
                    applied
                    and row.link_revision == revision
                    and row.desired_link_revision == revision
                    and row.desired_spi_url == url
                )
            (updated if applied else pending).append(pair)
        return {"key": key, "updated": updated, "pending": pending}
