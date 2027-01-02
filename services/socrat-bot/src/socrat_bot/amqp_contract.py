"""AMQP v1: untrusted bytes -> validated application calls. No HTTP transport."""

import json
import math
import os
import re
import time
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from . import identity, wishlists
from .amqp_tables import principal
from .api_access import Grant
from .db import session

LIMIT = 256 * 1024
ALERT = {"postMessage": "messages:send messages:advanced"}
POLICY = {
    "bot-releases": {"releaseEvent": "releases:publish"},
    "bot-alerts": ALERT,
    "bot-failures": ALERT,
    "bot-spi": {
        "getCard": "cards:read",
        "listCards": "cards:read",
        "addCardLink": "cards:link",
        "addCardNote": "cards:note",
    },
    "bot-wishlist": {
        "wishlistPair": "wishlist:pair",
        "wishlistNotify": "wishlist:notify",
    },
}


class Extension(Protocol):
    def __call__(
        self,
        op: Literal[
            "patchMessage",
            "createLinkCode",
            "createBroadcast",
            "getAction",
            "getAudience",
            "postMessage",
        ],
        payload: BaseModel,
        grant: Grant,
    ) -> Awaitable[dict]: ...


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def number(value):
    n = float(value)
    if not math.isfinite(n):
        raise ValueError
    return n


def loads(raw):
    return json.loads(
        raw, object_pairs_hook=unique, parse_float=number, parse_constant=number
    )


def encode(data):
    return json.dumps(
        data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()


def timestamp(s):
    if not isinstance(s, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|\+00:00)", s
    ):
        raise ValueError
    return datetime.fromisoformat(s).timestamp()


def decode(raw, p):
    if (
        len(raw) > LIMIT
        or p.content_type != "application/json"
        or p.delivery_mode != 2
        or p.reply_to is not None
    ):
        raise ValueError
    d = loads(raw.decode())
    if (
        not isinstance(d, dict)
        or set(d) != {"v", "id", "op", "issued_at", "expires_at", "payload"}
        or type(d["v"]) is not int
        or d["v"] != 1
    ):
        raise ValueError
    if not isinstance(d["id"], str) or not (
        str(UUID(d["id"])) == d["id"] == p.message_id == p.correlation_id
    ):
        raise ValueError
    if (
        not isinstance(d["payload"], dict)
        or not isinstance(d["op"], str)
        or not re.fullmatch("[A-Za-z][A-Za-z0-9]{0,63}", d["op"])
    ):
        raise ValueError
    start = timestamp(d["issued_at"])
    if start > time.time() + 60 or not 0 < timestamp(d["expires_at"]) - start <= 86400:
        raise ValueError
    encode(d)
    return d


def authorize(channel, op):
    required = POLICY[channel].get(op)
    if not required:
        return None
    with session() as db:
        scopes = db.scalar(
            select(principal.c.scopes).where(
                principal.c.channel == channel, principal.c.expires > time.time()
            )
        )
    if scopes and set(required.split()) <= set(scopes.split()):
        return Grant(frozenset(required.split()), frozenset())


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Alert(Strict):
    status: Literal["firing", "resolved"]
    labels: dict[str, str]
    annotations: dict[str, str] = {}
    fingerprint: str = ""
    spi_episode: str | None = None
    generatorURL: str = ""
    startsAt: str = ""
    endsAt: str = ""
    name: str = ""
    summary: str = ""


class Query(Strict):
    episode: str | None = None
    status: Literal["all", "firing", "resolved"] = "firing"


class Item(Strict):
    key: str


class Copy(Strict):
    chat_id: int
    message_id: int


class Signed(Strict):
    raw: str
    signature: str


@dataclass
class Call:
    fn: object
    args: tuple
    key: str = ""
    resolved: bool = False


def prepare(d, grant, *, verified_at=None):
    from . import app

    op, p = d["op"], d["payload"]
    if op == "listCards" and not p:
        p = {"query": {}}
    if op in ("listCards", "getCard"):
        if set(p) != {"query"}:
            raise ValueError
        if op == "listCards":
            q = Query.model_validate(p["query"])
            return Call(app.get_cards, (q.status, q.episode, grant))
        return Call(app.get_card_item, (Item.model_validate(p["query"]).key, grant))
    if set(p) != {"body"} or not isinstance(b := p["body"], dict):
        raise ValueError
    if op == "releaseEvent":
        from .releases import Release, project

        event = Release.model_validate(b)
        return Call(project, (event,), event.key)
    if op.startswith("wishlist"):
        signed = Signed.model_validate(b)
        raw = signed.raw.encode()
        encode(loads(signed.raw))
        bot = app.ptb.bot if app.ptb and getattr(app.ptb, "running", True) else None
        if op == "wishlistPair":
            identity.authenticate(raw, signed.signature)
            return Call(identity.signed_request, (raw, signed.signature, bot))
        return Call(
            wishlists.process,
            (
                wishlists.authenticate(raw, signed.signature, verified_at=verified_at),
                bot,
            ),
        )
    if "alert" in b:
        Alert.model_validate(b["alert"])
    if op == "postMessage":
        if set(b) not in (
            {"chat_id", "alert"},
            {"chat_id", "alerts"},
            {"chat_id", "alert", "images"},
            {"chat_id", "alerts", "images"},
        ):
            raise ValueError
        body = app.OutMessage.model_validate(b, strict=True)
        if body.chat_id not in app.owner_ids():
            raise HTTPException(403)
        if "alerts" in b:
            if len(body.alerts) != 1:
                raise ValueError
            Alert.model_validate(body.alerts[0])
        card = app.card_from_request(body)
        key = card.key
        if os.getenv("BOT_BOUNDED_ALERTS") == "true" and not (body.alert or body.alerts[0]).get("spi_episode"):
            # Never adopt a private legacy incident keyed only by alert name.
            key = "forum/failure/" + d["id"]
        return Call(
            app.post_message, (body, grant), key, card.status == "resolved"
        )
    model, fn = {
        "addCardLink": (app.CardLinkIn, app.add_card_link),
        "addCardNote": (app.CardNoteIn, app.add_card_note),
    }[op]
    if b.keys() - model.model_fields.keys():
        raise ValueError
    body = model.model_validate(b, strict=True)
    for copy in b.get("expected_copies") or []:
        Copy.model_validate(copy)
    if bool(body.key) == bool(body.alert):
        raise ValueError
    return Call(fn, (body, grant), body.key or app.build_alert(body.alert).key)
