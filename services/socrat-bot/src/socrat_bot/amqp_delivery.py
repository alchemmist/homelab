"""Commit projections before ACK. Links point to outgoing work, not AMQP payloads."""

import json
import os
import time
import uuid
from dataclasses import replace

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from . import delivery, media
from .amqp_contract import authorize, timestamp
from .amqp_tables import inbox
from .amqp_work import enqueue, order_incident, result, stats, try_lock
from .db import session
from .logic import audit
from .models import AlertOutbox, Incident


def terminal(db, ch, d, raw):
    db.execute(
        inbox.update()
        .where(inbox.c.channel == ch, inbox.c.id == d["id"])
        .values(state="done", result=raw)
    )
    enqueue(db, ch, raw)
    audit(db, ch, "amqp.terminal", {"id": d["id"], "op": d["op"]})
    stats[ch, "terminal"] += 1


def commit(ch, d, call, where):
    from .app import card_from_request

    if not authorize(ch, d["op"]):
        raise HTTPException(403)
    with session() as db:
        row = db.execute(select(inbox).where(where).with_for_update()).one()
        if row.state == "projected":
            return json.loads(row.result)
        if row.state == "done":
            enqueue(db, ch, row.result)
            return None
        if call.key and not try_lock(db, "incident:" + call.key):
            raise HTTPException(503)
        if timestamp(d["expires_at"]) <= time.time():
            terminal(db, ch, d, result(d, 410, "expired"))
            return
        if d["op"] == "wishlistPair":
            data = call.fn(*call.args, transaction=db)
            terminal(db, ch, d, result(d, 200, data=data))
            return
        key = call.key
        if not key or (key.startswith("@named/") and d["op"] != "releaseEvent"):
            raise HTTPException(403)
        body = call.args[0]
        links = {"key": key, "op": d["op"]}
        if d["op"] == "releaseEvent":
            audience, jobs, snapshot = call.fn(db, body)
            links.update(audience=audience, snapshot=snapshot, preferred=None)
        elif d["op"] == "postMessage":
            alert = body.alert or body.alerts[0]
            bounded = os.getenv("BOT_BOUNDED_ALERTS") == "true"
            if bounded:
                from . import forum

                registry = forum.registry()
                labels = alert.get("labels", {})
                allowed = (
                    ch == "bot-alerts" and labels.get("severity") == "critical" and alert.get("spi_episode")
                ) or (
                    ch == "bot-failures" and labels.get("alertname") == "N8nWorkflowExecutionFailed"
                    and labels.get("severity") == "warning"
                )
                if not allowed or registry.mode != "forum" or registry.paused:
                    raise HTTPException(403)
                if time.time() >= timestamp(d["issued_at"]) + 300:
                    terminal(db, ch, d, result(d, 410, "expired"))
                    return
            order_incident(db, ch, d, call)
            from . import graph_jobs, primary_graphs

            graph = None
            # The savepoint rolls back optional work, including PostgreSQL timeouts.
            try:
                if graph_intent := primary_graphs.intent(alert):
                    with db.begin_nested():
                        graph = graph_jobs.enqueue(key, graph_intent, transaction=db)
                        db.flush()
            except (ValueError, TypeError, HTTPException, RuntimeError, SQLAlchemyError):
                graph = None
            audience, jobs, snapshot = delivery.submit_card(
                replace(card_from_request(body), key=key),
                images=body.images,
                metadata=True,
                primary_graph=graph,
                labels=alert.get("labels", {}),
                transaction=db,
            )
            if bounded:
                expected = {forum.target(db, addr) for addr in registry.resolve(labels)}
                if not expected or set(audience) != expected or not all(forum.topic(t) for t in audience):
                    raise HTTPException(403)
                deadline = min(timestamp(d["issued_at"]) + 300, timestamp(d["expires_at"]))
                for item in db.scalars(select(AlertOutbox).where(AlertOutbox.id.in_(jobs))):
                    item.payload = {
                        **item.payload,
                        "alert_deadline": min(deadline, item.payload.get("alert_deadline", deadline)),
                        "silent_alert": ch == "bot-failures" or alert.get("status") == "resolved",
                    }
            links.update(audience=audience, snapshot=snapshot, preferred=body.chat_id)
            if time.time() - timestamp(d["issued_at"]) > 300:
                # Anchor to creation, never to the last duplicate's arrival.
                from datetime import timedelta

                for job in db.scalars(
                    select(AlertOutbox).where(AlertOutbox.id.in_(jobs))
                ):
                    if job.payload.get("priority", 3) >= 2 and not job.attempts:
                        job.available_at = max(
                            job.available_at, job.queued_at + timedelta(seconds=30)
                        )
        elif d["op"] == "addCardLink":
            pairs, jobs = delivery.publish_spi(
                key,
                body.url,
                body.label,
                body.revision,
                body.expected_copies,
                transaction=db,
            )
            links.update(pairs=pairs, url=body.url, revision=body.revision)
        elif d["op"] == "addCardNote":
            note = " ".join(body.text.split())
            if not note or len(note) > 240:
                raise HTTPException(400)
            try:
                audience, jobs = delivery.annotate_card(key, note=note, transaction=db)
            except LookupError as exc:
                raise HTTPException(404) from exc
            except ValueError as exc:
                raise HTTPException(409) from exc
            links.update(audience=audience)
        else:
            raise HTTPException(403)
        links.update(
            jobs=[str(j) for j in jobs], generation=db.get(Incident, key).generation
        )
        # Redelivery resumes these original revision IDs, not the domain mutation.
        links["deadline"] = time.time() + 120
        db.execute(
            inbox.update()
            .where(where)
            .values(state="projected", result=json.dumps(links))
        )
        return links


def response(db, d, info):
    key = info["key"]
    jobs = [uuid.UUID(j) for j in info["jobs"]]
    states = db.execute(
        select(AlertOutbox.done, AlertOutbox.failure, AlertOutbox.payload).where(
            AlertOutbox.id.in_(jobs)
        )
    ).all()
    if any(not s.done for s in states) and time.time() < info["deadline"]:
        return None
    incident = db.get(Incident, key, with_for_update=True)
    if not incident or incident.generation != info["generation"]:
        return result(d, 409, "conflict")
    if d["op"] == "addCardLink":
        data = delivery.spi_acknowledgements(
            key, info["pairs"], jobs, info["url"], info["revision"]
        )
    else:
        copies = delivery.delivered_copies(
            key, info["audience"], jobs, exact=d["op"] == "addCardNote"
        )
        if d["op"] == "addCardNote":
            return result(d, 200, data={"key": key, "updated": copies})
        if (
            info["audience"]
            and not copies
            and not (
                incident.status == "resolved"
                and all(s.done and not s.failure for s in states)
            )
        ):
            if any(s.payload.get("superseded") for s in states):
                return result(d, 409, "conflict")
            if any(s.failure == "uncertain" or not s.done for s in states):
                return result(d, 503, "uncertain")
            return result(d, 502, "delivery_failed")
        if d["op"] == "releaseEvent":
            return result(d, 200, data={"delivered": bool(copies)})
        data = {"key": key, "copies": copies}
        if "/spi/" in key:
            data.update(episode=key.rsplit("/spi/", 1)[1], immutable_key=True)
        if copies:
            chosen = next(
                (c for c in copies if c["chat_id"] == info["preferred"]), copies[0]
            )
            data.update(id=chosen["message_id"], chat_id=chosen["chat_id"])
        snapshot = info["snapshot"]
        snapshot["revisions"] = {int(k): v for k, v in snapshot["revisions"].items()}
        if snapshot["revisions"]:
            data["attachments"] = media.status(key, info["audience"], snapshot)
    return result(d, 200, data=data)


def check(d, info):
    with session() as db:
        return response(db, d, info)
