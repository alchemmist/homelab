"""Only this adapter translates immutable internal target keys to Telegram addresses."""

import json
import os
import time
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from .db import session
from .models import ForumBudget, ForumTarget

# Legacy chat_id columns hold target keys. Telegram IDs use at most 52 bits;
# reserve a disjoint bigint interval for negative, DB-allocated topic keys.
BASE = -(1 << 62)
Name = Annotated[
    str, Field(pattern=r"^[a-z][a-z0-9_-]*(\.[a-z][a-z0-9_-]*)+$", max_length=80)
]


class Config(BaseModel, extra="forbid", strict=True):
    pass


class Address(Config):
    title: str | None = Field(default=None, min_length=1, max_length=80)
    chat_id: int = Field(ge=-(1 << 63), le=-1000000000001)
    message_thread_id: int = Field(gt=1, le=2147483647)


class Rule(Config):
    labels: dict[str, str] = Field(min_length=1)
    targets: list[Name] = Field(min_length=1)


class Registry(Config):
    paused: bool = False
    version: int = Field(ge=1, le=1)
    destinations: dict[Name, Address]
    mode: Literal["dm", "mixed", "forum"] = "dm"
    default: list[Name] = []
    rules: list[Rule] = []
    exclude_dm: list[Annotated[int, Field(gt=0)]] = []

    @model_validator(mode="after")
    def validate_routes(self):
        pairs = {(a.chat_id, a.message_thread_id) for a in self.destinations.values()}
        if len(pairs) != len(self.destinations):
            raise ValueError("duplicate address")
        if (
            self.mode == "dm"
            and (self.rules or self.default)
            or self.mode != "dm"
            and not self.default
        ):
            raise ValueError("invalid default")
        for index, rule in enumerate(self.rules):
            if any(not key.strip() for key in rule.labels) or any(
                earlier.labels.items() <= rule.labels.items()
                for earlier in self.rules[:index]
            ):
                raise ValueError("empty or unreachable match")
        if self.exclude_dm and self.mode != "mixed":
            raise ValueError("mixed only")
        if any(
            set(names) - self.destinations.keys()
            for names in [self.default, *(r.targets for r in self.rules)]
        ):
            raise ValueError("unknown target")
        return self

    def resolve(self, labels):
        names = next(
            (r.targets for r in self.rules if r.labels.items() <= labels.items()),
            self.default,
        )
        return [self.destinations[n] for n in dict.fromkeys(names)]


def unique(items):
    if len(dict(items)) != len(items):
        raise ValueError("duplicate key")
    return dict(items)


def registry():
    raw = os.getenv("BOT_DESTINATIONS")
    if raw is None:
        return Registry(version=1, destinations={})
    try:
        return Registry.model_validate(json.loads(raw, object_pairs_hook=unique))
    except ValueError:
        raise RuntimeError("Invalid BOT_DESTINATIONS; refusing delivery") from None


def target(db, address):
    from .escalation import insert_once

    existing = lookup(db, address.chat_id, address.message_thread_id)
    if existing is not None:
        return existing
    insert_once(
        db, ForumTarget, {"chat": address.chat_id, "thread": address.message_thread_id}
    )
    return lookup(db, address.chat_id, address.message_thread_id)


def lookup(db, chat, thread):
    number = db.scalar(select(ForumTarget.id).filter_by(chat=chat, thread=thread))
    return BASE + number if number else None


def topic(key):
    return BASE < key <= BASE + 2147483647


def address(db, key, send=False):
    if not topic(key):
        return {"chat_id": key}
    row = db.get(ForumTarget, key - BASE)
    return {"chat_id": row.chat, **({"message_thread_id": row.thread} if send else {})}


def reserve(key, send, block=0):
    """Read the old guard during cutover. New reservations belong to telegram_policy."""
    with session() as db:
        fields = address(db, key, send)
        if registry().paused:
            return fields, 60
        from . import telegram_policy as tg
        full = address(db, key, True)
        scope = f"{tg.bot_id()}:{full['chat_id']}:{full['message_thread_id']}"
        state = db.scalar(select(tg.limits.c.state).where(tg.limits.c.key == scope)) or {}
        if state.get("paused"):
            return fields, 60
        budget = db.get(ForumBudget, fields["chat_id"])
        now = time.time()
        until = max(budget.blocked, max(budget.history, default=0) + 61) if budget else 0
        return fields, max(0, until - now)


def rejection(key, data):
    code = data.get("error_code")
    if code == 429:
        return "throttled", max(1, int((data.get("parameters") or {}).get("retry_after", 60)))
    if code in (400, 403, 404):
        return ("forbidden" if code == 403 else "check_topic_or_payload"), 0
    return "transient", 0


def metrics():
    """Aggregate gauges only; no destination, chat or producer labels."""
    from sqlalchemy import BigInteger, cast, func

    from .graph_jobs import aware
    from .models import AlertOutbox, ImageDelivery, utcnow

    with session() as db:
        pending = AlertOutbox.done.is_(False)
        oldest, depth, retries, dead = db.execute(
            select(
                func.min(AlertOutbox.queued_at).filter(pending),
                func.count().filter(pending),
                func.count().filter(pending, AlertOutbox.failure.is_not(None)),
                func.count().filter(
                    AlertOutbox.done.is_(True), AlertOutbox.failure.is_not(None)
                ),
            ).where(
                cast(AlertOutbox.payload["chat_id"].as_string(), BigInteger).between(
                    BASE + 1, BASE + 2147483647
                )
            )
        ).one()
        failed_images = db.scalar(
            select(func.count())
            .select_from(ImageDelivery)
            .where(ImageDelivery.failures >= 6)
        )
        values = {
            "pending": depth,
            "retrying": retries,
            "failed": dead,
            "failed_images": failed_images,
            "queue_age_seconds": max(0, int((utcnow() - aware(oldest)).total_seconds()))
            if oldest
            else 0,
        }
        return "".join(f"socrat_forum_{key} {value}\n" for key, value in values.items())
