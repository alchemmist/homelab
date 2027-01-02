import hashlib
import json
import os
import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from . import forum
from .broadcast_delivery import deliver_broadcast, stage
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from socrat_bot.models import (
    Action,
    Audit,
    Broadcast,
    LinkCode,
    TelegramCard,
    User,
    UserInterest,
    utcnow,
)

ACTION_TYPES = {
    "alert.silence",
    "broadcast.send",
    "broadcast.cancel",
}


def owner_ids() -> set[int]:
    raw = os.environ.get("TELEGRAM_OWNER_ID", "").strip()
    return {int(raw)} if raw else set()


def broadcast_zone() -> ZoneInfo:
    return ZoneInfo(os.environ.get("BROADCAST_TZ", "Europe/Moscow"))


def ensure_user(db: Session, telegram_id: int, username: str | None = None) -> User:
    user = db.scalar(select(User).where(User.telegram_id == telegram_id).with_for_update().execution_options(populate_existing=True))
    configured = owner_ids()
    has_owner = db.scalar(select(User.id).where(User.role == "owner")) is not None
    promote = telegram_id in configured or (not configured and not has_owner)
    if user is None:
        user = User(
            telegram_id=telegram_id,
            role="owner" if promote else "user",
            interested_in_vpn=False,
            interested_in_alerts=promote,
            alerts_approved=promote,
            admin_level=alert_levels()[0] if promote else alert_levels()[-1],
            receive_level=alert_levels()[-1],
        )
        db.add(user)
    elif promote and user.role != "owner":
        user.role = "owner"
        user.interested_in_alerts = True
        user.alerts_approved = True
        user.admin_level = alert_levels()[0]
        user.receive_level = max(user.receive_level, user.admin_level)
    if user.role == "owner":
        user.alerts_approved = True
    if username is not None:
        user.username = username.lstrip("@") or None
    db.flush()
    return user


def ensure_owner(db: Session, telegram_id: int) -> User | None:
    user = ensure_user(db, telegram_id)
    return user if user.role == "owner" else None


def is_owner(db: Session, telegram_id: int) -> bool:
    return ensure_owner(db, telegram_id) is not None


def mark_vpn(db: Session, telegram_id: int, username: str | None = None) -> User:
    user = ensure_user(db, telegram_id, username)
    user.interested_in_vpn = True
    audit(db, str(telegram_id), "vpn.opt_in", {"role": user.role})
    return user


def begin_mailing(db: Session, chat_id: int, text: str, entities=None) -> Broadcast:
    from .entities import normalize
    row = Broadcast(text=text, entities=normalize(text, entities), status="choosing", chat_id=chat_id)
    db.add(row)
    db.flush()
    return row


def mailing_dates(now: datetime, days: int = 7) -> list[date]:
    start = now.astimezone(broadcast_zone()).date()
    return [start + timedelta(days=offset) for offset in range(days)]


def mailing_hours(day: date, now: datetime) -> list[int]:
    """Hours 8 through 22 inclusive. Today skips hours that already started."""
    local = now.astimezone(broadcast_zone())
    first = 8
    if day == local.date():
        first = max(8, local.hour + 1)
    if first > 22:
        return []
    return list(range(first, 23))


def mailing_slot(day: date, hour: int) -> datetime:
    local = datetime.combine(day, time(hour, 0), tzinfo=broadcast_zone())
    return local.astimezone(timezone.utc)


def schedule_broadcast(db: Session, chat_id: int, send_at: datetime, text: str) -> Broadcast:
    row = Broadcast(text=text, status="scheduled", chat_id=chat_id, send_at=send_at)
    db.add(row)
    db.flush()
    audit(db, str(chat_id), "broadcast.schedule", {"id": str(row.id), "send_at": send_at.isoformat()})
    return row


def stage_broadcast(db: Session, row: Broadcast) -> list[int]:
    return stage(db, row, [user.telegram_id for user in mailing_audience(db, row.audience_group)])


def claim_due_broadcasts(db: Session, now: datetime | None = None) -> list[Broadcast]:
    moment = now or datetime.now(timezone.utc)
    rows = list(
        db.scalars(
            select(Broadcast).where(Broadcast.status.in_(("scheduled", "group_scheduled")), Broadcast.send_at.is_not(None), Broadcast.send_at <= moment)
        )
    )
    claimed = []
    for row in rows:
        if db.execute(update(Broadcast).where(
            Broadcast.id == row.id, Broadcast.status == row.status,
        ).values(status="sending")).rowcount:
            try:
                stage_broadcast(db, row)
            except ValueError:  # Refuse an invalid group without starving other due mailings.
                row.status = "failed"
                continue
            claimed.append(row)
    db.flush()
    return claimed


def audit(db: Session, actor: str, event: str, detail: dict) -> None:
    db.add(Audit(actor=actor, event=event, detail=detail))


def create_action(
    db: Session,
    *,
    type_: str,
    payload: dict,
    chat_id: int,
    idempotency_key: str,
    message_id: int | None = None,
    ttl_seconds: int | None = None,
    refresh: bool = False,
) -> Action:
    existing = db.scalar(select(Action).where(Action.idempotency_key == idempotency_key))
    if existing:
        if refresh and existing.status == "pending":
            existing.payload = payload
            existing.chat_id = chat_id
        return existing
    expires = utcnow() + timedelta(seconds=ttl_seconds) if ttl_seconds else None
    row = Action(
        type=type_,
        payload=payload,
        chat_id=chat_id,
        message_id=message_id,
        idempotency_key=idempotency_key,
        expires_at=expires,
    )
    db.add(row)
    db.flush()
    return row


def open_card(db: Session, key: str, chat_id: int, firing: bool) -> TelegramCard:
    """Return the card row without changing its Telegram message.

    Status and message id are stored only after Telegram accepts the update.
    """
    del firing
    row = db.get(TelegramCard, (key, chat_id))
    if row is None:
        row = TelegramCard(key=key, chat_id=chat_id, generation=1, status="firing")
        db.add(row)
        db.flush()
        return row
    return row


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def argv_hash(argv: list[str]) -> str:
    return hashlib.sha256(json.dumps(argv, ensure_ascii=False).encode()).hexdigest()


def issue_link_code(db: Session, panel_client_id: str, ttl_seconds: int = 900) -> str:
    code = uuid.uuid4().hex[:16]
    db.add(
        LinkCode(
            code=code,
            panel_client_id=panel_client_id,
            expires_at=utcnow() + timedelta(seconds=ttl_seconds),
        )
    )
    db.flush()
    return code


def consume_link(db: Session, telegram_id: int, code: str) -> str:
    row = db.get(LinkCode, code)
    now = datetime.now(timezone.utc)
    if row is None or row.used_by is not None or row.expires_at.replace(tzinfo=timezone.utc) < now:
        return "invalid"
    user = db.scalar(select(User).where(User.telegram_id == telegram_id))
    if user is None:
        user = ensure_user(db, telegram_id)
    user.panel_client_id = row.panel_client_id
    row.used_by = telegram_id
    audit(db, str(telegram_id), "vpn.link", {"panel_client_id": row.panel_client_id})
    return "linked"


def vpn_audience(db: Session) -> list[User]:
    return list(db.scalars(select(User).where(User.interested_in_vpn.is_(True))))


def mailing_members(group, chat=None):
    from .mailing_compose import GROUPS

    groups = (group or "").split(",")
    if not set(groups) <= set(GROUPS):
        raise ValueError("Unknown mailing group; delivery refused")
    conditions = [
        User.alerts_active if key == "alerts" else User.interests.any(
            (UserInterest.topic == key) & UserInterest.enabled
        ) for key in groups
    ]
    query = select(User).where(or_(*conditions))
    return query.where(User.telegram_id == chat) if chat is not None else query


def mailing_audience(db: Session, group: str | None) -> list[User]:
    return list(db.scalars(mailing_members(group).order_by(User.telegram_id)))


def card_messages(db: Session, key: str) -> list[tuple[int, int]]:
    rows = db.scalars(
        select(TelegramCard)
        .where(TelegramCard.key == key, TelegramCard.message_id.is_not(None))
        .order_by(TelegramCard.chat_id)
    )
    return [(forum.address(db, row.chat_id)["chat_id"], int(row.message_id)) for row in rows if row.message_id]



def audience(db: Session) -> dict:
    def person(user: User) -> dict:
        return {"telegram_id": user.telegram_id, "username": user.username, "admin_level": user.admin_level, "receive_level": user.receive_level}

    from .mailing_compose import GROUPS

    return {group: [person(user) for user in mailing_audience(db, group)] for group in GROUPS}



def card_view(key: str, copies: list[TelegramCard], incident=None) -> dict:
    from sqlalchemy.orm import object_session

    if incident:
        copies = [row for row in copies if row.generation == incident.generation]
    statuses = {row.status for row in copies}
    spi = next((row for row in copies if row.spi_url), None)
    note = next((row.note for row in copies if row.note), None)
    return {
        "key": key,
        "generation": incident.generation
        if incident
        else max(row.generation for row in copies),
        "level": incident.level if incident else None,
        "escalation_history": incident.history if incident else [],
        "status": incident.status
        if incident
        else "firing"
        if "firing" in statuses
        else "resolved",
        "text_stored": any(bool(row.text) for row in copies),
        "spi_url": spi.spi_url if spi else None,
        "spi_label": spi.spi_label if spi else None,
        "note": note,
        "copies": [
            {
                **forum.address(object_session(row), row.chat_id),
                "message_id": row.message_id,
                "generation": row.generation,
                "status": row.status,
                "text_stored": bool(row.text),
            }
            for row in copies
        ],
    }


def get_card(db: Session, key: str) -> dict | None:
    if key.startswith("@named/"):
        return None
    rows = list(db.scalars(select(TelegramCard).where(TelegramCard.key == key).order_by(TelegramCard.chat_id)))
    if not rows:
        return None
    from socrat_bot.models import Incident
    return card_view(key, rows, db.get(Incident, key))


def list_cards(db: Session, status: str = "firing", episode: str | None = None) -> list[dict]:
    query = select(TelegramCard).where(~TelegramCard.key.startswith("@named/"))
    if episode is not None:
        query = query.where(TelegramCard.key.endswith("/spi/" + episode, autoescape=True))
    rows = db.scalars(query.order_by(TelegramCard.key, TelegramCard.chat_id))
    grouped: dict[str, list[TelegramCard]] = {}
    for row in rows:
        grouped.setdefault(row.key, []).append(row)
    cards = []
    for key, copies in grouped.items():
        from socrat_bot.models import Incident
        view = card_view(key, copies, db.get(Incident, key))
        if status != "all" and view["status"] != status:
            continue
        cards.append(view)
    return cards


def alert_recipients(db: Session) -> list[User]:
    return list(db.scalars(select(User).where(User.alerts_active.is_(True)).order_by(User.telegram_id)))


def owners(db: Session) -> list[User]:
    return list(db.scalars(select(User).where(User.role == "owner").order_by(User.telegram_id)))


def approve_alerts(db: Session, telegram_id: int, username: str | None = None) -> User:
    user = ensure_user(db, telegram_id, username)
    if not user.alerts_approved:
        # Permission is independent: approval never invents an interest or
        # reverses an opt-out while the request was awaiting approval.
        user.alerts_approved = True
        audit(db, str(telegram_id), "alerts.approve", {"role": user.role})
    return user


def interest_users(db: Session, topic: str) -> list[User]:
    return list(db.scalars(select(User).where(User.interests.any(
        (UserInterest.topic == topic) & UserInterest.enabled
    )).order_by(User.telegram_id)))


def format_interest_users(label: str, users: list[User]) -> str:
    ordered = sorted(users, key=lambda user: user.telegram_id)
    if not ordered:
        return f"Interested in {label}: 0"
    lines = [f"Interested in {label}: {len(ordered)}"]
    lines.extend(
        f"\u2022 @{user.username}" if user.username else f"\u2022 {user.telegram_id}" for user in ordered
    )
    return "\n".join(lines)


def format_vpn_clients(users: list[User]) -> str:
    return format_interest_users("VPN", users)


async def apply_action(db: Session, action: Action, actor: str) -> dict:
    if action.type == "alert.silence":
        from .models import Incident

        key = action.payload.get("key")
        incident = db.get(Incident, key) if key else None
        if incident and (incident.dm_policy or {}).get("forum"):
            # A second operator may press on a sibling before the first edit.
            # Serialize admission on the incident, releasing it before HTTP.
            db.refresh(incident, with_for_update=True)
            generation = f":g{incident.generation}:"
            if incident.status != "firing" or generation not in action.idempotency_key:
                return {"status": "stale"}
            sibling = db.scalar(
                select(Action.id).where(
                    Action.id != action.id,
                    Action.type == "alert.silence",
                    Action.status.in_(["running", "done"]),
                    Action.payload["key"].as_string() == key,
                    Action.idempotency_key.contains(generation),
                ).limit(1)
            )
            if sibling:
                return {"status": "stale"}
        # Concurrent callbacks must not both POST. Do not block the event loop
        # waiting for a transaction that is itself awaiting Alertmanager I/O.
        action = db.scalar(select(Action).where(Action.id == action.id).with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if action is None:
            return {"status":"running"}
    if action.status != "pending" and not (action.type == "alert.silence" and action.status == "failed"):
        stored = dict(action.result or {})
        stored["replayed"] = True
        stored.setdefault("status", action.status)
        return stored
    if action.expires_at and as_utc(action.expires_at) < datetime.now(timezone.utc):
        action.status = "expired"
        action.result = {"status": "expired"}
        return action.result
    action.status = "running"
    db.flush()
    if action.type == "alert.silence":
        # Durable claim before Alertmanager I/O. Never automatically repeat an
        # ambiguous running claim after a process crash.
        db.commit()
    try:
        result = await _dispatch(db, action)
    except Exception as exc:
        action.status = "failed"
        action.result = ({"status": "failed", "reason": "unconfirmed", "stage": type(exc).__name__, "attempted_at": datetime.now(timezone.utc).timestamp()}
                         if action.type == "alert.silence" else {"status": "failed", "error": str(exc)})
        audit(db, actor, action.type, action.result)
        return action.result
    action.status = "failed" if result.get("status") == "failed" else "done"
    action.result = result
    audit(db, actor, action.type, result)
    return result


async def _dispatch(db: Session, action: Action) -> dict:
    if action.type == "alert.silence":
        from socrat_bot.mute_transport import execute
        return await execute(action, action.result)
    if action.type == "broadcast.send":
        row = db.get(Broadcast, uuid.UUID(action.payload["broadcast_id"]), with_for_update=True)
        if row is None or row.status not in {"preview", "draft"}:
            return {"status": "unavailable", "sent": 0, "failed": []}
        recipients = stage_broadcast(db, row)
        db.commit()  # Persist the action and audience together before HTTP.
        return await deliver_broadcast(row.text, recipients, row.id)
    if action.type == "broadcast.cancel":
        row = db.get(Broadcast, uuid.UUID(action.payload["broadcast_id"]))
        if row:
            row.status = "cancelled"
        return {"status": "cancelled"}
    raise ValueError(f"unknown action {action.type}")


def alert_levels() -> list[int]:
    """Ascending positive unique tiers; lower numbers are higher authority."""
    levels = [int(n.strip()) for n in os.environ.get("ALERT_LEVELS", "10,20").split(",")]
    if not levels or any(n <= 0 for n in levels) or levels != sorted(set(levels)):
        raise ValueError("ALERT_LEVELS must be sorted positive unique integers")
    return levels
