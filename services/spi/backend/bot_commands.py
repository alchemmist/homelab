"""Transactional bot-spi outbox and terminal receipt ledger, independent of RabbitMQ."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable

    from services.spi.backend.telegram_links import APPLIED_RESCHEDULE, LABEL, Links
else:
    from telegram_links import APPLIED_RESCHEDULE, LABEL

MAX_BYTES = 256 * 1024
LIFETIME = 3600
RETENTION = 8 * 86400
MAX_COPIES = 1000
MAX_KEY = 1024
MAX_OPEN = 64
LIST = "listCards"
LINK = "addCardLink"
HTTP_OK = 200
ERRORS = {
    400: {"invalid_request"},
    401: {"unauthorized"},
    403: {"forbidden"},
    404: {"not_found"},
    409: {"conflict"},
    410: {"expired", "result_expired"},
    413: {"result_too_large"},
    422: {"invalid_request"},
    503: {"exhausted", "uncertain"},
}


def initialize(db: sqlite3.Connection) -> None:
    """Keep one outstanding or quarantined command per episode, across revisions."""
    db.executescript("""
        CREATE TABLE IF NOT EXISTS spi_bot_commands (
          id TEXT PRIMARY KEY, episode TEXT NOT NULL, op TEXT NOT NULL,
          request TEXT, issued REAL NOT NULL, expires REAL NOT NULL,
          available REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
          state TEXT NOT NULL, outcome TEXT, result_digest TEXT, settled REAL);
        CREATE UNIQUE INDEX IF NOT EXISTS spi_bot_episode ON spi_bot_commands(episode)
          WHERE state!='done';
        CREATE INDEX IF NOT EXISTS spi_bot_due ON spi_bot_commands(state,available);
        """)


def fence_http(db: sqlite3.Connection) -> None:
    """Keep possibly submitted HTTP edits out of AMQP, even after a lease expires."""
    rows = db.execute(
        "SELECT l.episode FROM spi_links l WHERE (l.owner IS NOT NULL OR l.lease!=0 OR "
        "(l.state!='applied' AND NOT ("
        "(l.attempts=0 AND l.error IS NULL) OR "
        "coalesce(l.error,'') IN ('WAIT_RECEIPT','WAIT_IMMUTABLE_RECEIPT','BOT_AMQP_PENDING') OR "
        "coalesce(json_extract(l.acknowledgement,'$.transport'),'')='amqp'))) "
        "AND NOT EXISTS (SELECT 1 FROM spi_bot_commands b WHERE b.episode=l.episode "
        "AND b.state!='done')"
    ).fetchall()
    now = time.time()
    db.executemany(
        "INSERT INTO spi_bot_commands(id,episode,op,issued,expires,available,state,outcome) "
        "VALUES(?,?,?,?,?,?,'held','http_review')",
        [(str(uuid.uuid4()), row[0], LINK, now, now, now) for row in rows],
    )


def _timestamp(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat()


def _encode(data: object) -> str:
    return json.dumps(
        data, sort_keys=True, allow_nan=False, separators=(",", ":"), ensure_ascii=False
    )


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _copies(value: object) -> list[dict[str, int]]:
    if not isinstance(value, list) or len(value) > MAX_COPIES:
        raise ValueError
    copies = []
    for item in value:
        if not isinstance(item, dict):
            raise TypeError
        chat, message = item.get("chat_id"), item.get("message_id")
        if type(chat) is not int or type(message) is not int or message <= 0:
            raise ValueError
        copies.append({"chat_id": chat, "message_id": message})
    return copies


def _receipt(card: object, episode: str) -> dict[str, object]:
    if not isinstance(card, dict):
        raise TypeError
    key = card.get("key")
    if (
        card.get("episode") != episode
        or card.get("immutable_key") is not True
        or not isinstance(key, str)
        or len(key) > MAX_KEY
        or not key.endswith("/spi/" + episode)
    ):
        raise ValueError
    return {
        "episode": episode,
        "key": key,
        "immutable_key": True,
        "copies": _copies(card.get("copies")),
    }


def _stage(
    db: sqlite3.Connection, episode: str, op: str, payload: dict[str, object], now: float
) -> None:
    identifier = str(uuid.uuid4())
    request = _encode(
        {
            "v": 1,
            "id": identifier,
            "op": op,
            "issued_at": _timestamp(now),
            "expires_at": _timestamp(now + LIFETIME),
            "payload": payload,
        }
    )
    valid = re.fullmatch("[0-9a-f]{64}", episode) and payload and len(request.encode()) <= MAX_BYTES
    db.execute(
        "INSERT INTO spi_bot_commands(id,episode,op,request,issued,expires,"
        "available,state,outcome) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (
            identifier,
            episode,
            op,
            request,
            now,
            now + LIFETIME,
            now,
            "pending" if valid else "held",
            None if valid else "invalid_intent",
        ),
    )


def _stage_link(db: sqlite3.Connection, now: float) -> None:
    row = db.execute(
        "SELECT l.*,r.receipt FROM spi_links l JOIN spi_card_receipts r ON r.episode=l.episode "
        "WHERE l.available<=? AND l.lease<=? AND json_array_length(r.receipt,'$.copies')>0 "
        "AND NOT EXISTS (SELECT 1 FROM spi_bot_commands b WHERE b.episode=l.episode "
        "AND b.state!='done') "
        "ORDER BY l.available,l.episode LIMIT 1",
        (now, now),
    ).fetchone()
    if not row:
        return
    episode = row["episode"]
    payload: dict[str, object] = {}
    try:
        receipt = _receipt(json.loads(row["receipt"]), episode)
    except (ValueError, TypeError):
        receipt = None
    if receipt:
        payload["body"] = {
            "key": receipt["key"],
            "label": LABEL,
            "revision": row["revision"],
            "url": row["url"],
            "expected_copies": receipt["copies"],
        }
    db.execute(
        "UPDATE spi_links SET state='pending',attempts=attempts+1,error='BOT_AMQP_PENDING' "
        "WHERE episode=?",
        (episode,),
    )
    _stage(db, episode, LINK, payload, now)


def _stage_lookup(db: sqlite3.Connection, now: float) -> None:
    row = db.execute(
        "SELECT l.episode FROM (SELECT episode FROM spi_links UNION SELECT episode FROM jobs "
        "WHERE state='complete' AND issue>0) l "
        "LEFT JOIN spi_card_receipts r ON r.episode=l.episode "
        "LEFT JOIN spi_card_discovery d ON d.episode=l.episode "
        "WHERE coalesce(json_array_length(r.receipt,'$.copies'),0)=0 "
        "AND coalesce(d.available,0)<=? "
        "AND NOT EXISTS (SELECT 1 FROM spi_bot_commands b WHERE b.episode=l.episode "
        "AND b.state!='done') "
        "ORDER BY coalesce(d.available,0),l.episode LIMIT 1",
        (now,),
    ).fetchone()
    if row:
        query = {"status": "all", "episode": row[0]}
        _stage(db, row[0], LIST, {"query": query}, now)


def _lookup(
    db: sqlite3.Connection, links: Links, episode: str, data: dict[str, object], now: float
) -> str:
    cards = data.get("cards")
    if not isinstance(cards, list) or len(cards) > 1:
        raise ValueError
    if cards:
        card = _receipt(cards[0], episode)
        if card["copies"]:
            links.record_card_receipt(episode, card, connection=db)
            return "found"
    previous = db.execute(
        "SELECT attempts FROM spi_card_discovery WHERE episode=?", (episode,)
    ).fetchone()
    attempts = previous[0] if previous else 0
    db.execute(
        "INSERT INTO spi_card_discovery VALUES(?,?,?,'CARD_DISCOVERY_PENDING') "
        "ON CONFLICT(episode) DO UPDATE SET available=excluded.available,"
        "attempts=excluded.attempts,error=excluded.error",
        (episode, now + min(3600, 30 * 2 ** min(attempts, 7)), attempts + 1),
    )
    return "empty"


def _link(db: sqlite3.Connection, row: sqlite3.Row, data: dict[str, object], now: float) -> str:
    body = json.loads(row["request"])["payload"]["body"]
    if data.get("key") != body["key"]:
        raise ValueError
    updated, pending = _copies(data.get("updated")), _copies(data.get("pending"))
    current = db.execute(
        "SELECT l.*,r.receipt FROM spi_links l JOIN spi_card_receipts r ON r.episode=l.episode "
        "WHERE l.episode=? AND l.revision=? AND l.url=?",
        (row["episode"], body["revision"], body["url"]),
    ).fetchone()
    if not current:
        return "superseded"
    receipt = _receipt(json.loads(current["receipt"]), row["episode"])
    expected = body["expected_copies"]
    if receipt["key"] != body["key"] or receipt["copies"] != expected:
        return "superseded"
    applied = not pending and all(copy in updated for copy in expected)
    ack = {
        "expected": len(expected),
        "observed": len(updated),
        "verified": applied,
        "transport": "amqp",
    }
    db.execute(
        "UPDATE spi_links SET state=?,available=?,acknowledgement=?,error=? WHERE episode=?",
        (
            "applied" if applied else "pending",
            now + (APPLIED_RESCHEDULE if applied else min(3600, 2 ** min(current["attempts"], 12))),
            _encode(ack),
            None if applied else "COPIES_PENDING",
            row["episode"],
        ),
    )
    return "applied" if applied else "partial"


def decode(raw: bytes, identifier: str) -> dict[str, object]:
    """Validate the v1 envelope before canonical encoding and digesting the receipt."""
    if len(raw) > MAX_BYTES or str(uuid.UUID(identifier)) != identifier:
        raise ValueError
    result = json.loads(raw.decode(), object_pairs_hook=_unique)
    if not isinstance(result, dict) or type(result.get("ok")) is not bool:
        raise ValueError
    field = "data" if result["ok"] else "error"
    if (
        set(result) != {"v", "id", "op", "ok", "status", field}
        or type(result["v"]) is not int
        or result["v"] != 1
        or result["id"] != identifier
        or result["op"] not in (LIST, LINK)
        or type(result["status"]) is not int
        or not isinstance(result[field], dict)
    ):
        raise ValueError
    if result["ok"]:
        if result["status"] != HTTP_OK:
            raise ValueError
    else:
        error = result["error"]
        if set(error) != {"code"} or error["code"] not in ERRORS.get(result["status"], set()):
            raise ValueError
    return result


class Commands:
    """Each method commits before crossing the wire; the Store serializes all writers."""

    def __init__(self, links: Links, clock: Callable[[], float] = time.time) -> None:
        """Bind the same database used by publication, callbacks and receipt merging."""
        self.links = links
        self.clock = clock

    def sweep(self) -> None:
        """Fence missing results even while disconnected; retain held evidence for review."""
        with self.links.store.db() as db:
            now = self.clock()
            db.execute(
                "DELETE FROM spi_bot_commands WHERE state='done' AND settled<?", (now - RETENTION,)
            )
            db.execute(
                "UPDATE spi_bot_commands SET state='held',outcome='result_missing' "
                "WHERE state='pending' AND expires<=?",
                (now,),
            )

    def prepare(self, mode: str) -> tuple[str, bytes] | None:
        """Stage desired work and reserve one immutable attempt before any publication."""
        if mode not in {"amqp", "drain"}:
            return None
        with self.links.store.db() as db:
            now = self.clock()
            count = db.execute(
                "SELECT count(*) FROM spi_bot_commands WHERE state='pending'"
            ).fetchone()[0]
            if mode == "amqp" and count < MAX_OPEN:
                _stage_link(db, now)
                if count < MAX_OPEN - 1:
                    _stage_lookup(db, now)
            row = db.execute(
                "SELECT * FROM spi_bot_commands WHERE state='pending' AND available<=? "
                "AND expires>? ORDER BY available,issued,id LIMIT 1",
                (now, now),
            ).fetchone()
            if not row:
                return None
            delay = min(300, 15 * 2 ** min(row["attempts"], 5)) + secrets.randbelow(10)
            db.execute(
                "UPDATE spi_bot_commands SET available=?,attempts=attempts+1 WHERE id=?",
                (now + delay, row["id"]),
            )
            return row["id"], row["request"].encode()

    def accept(self, identifier: str, raw: bytes) -> bool:
        """Return true only after a correlated result and its effects commit together."""
        try:
            result = decode(raw, identifier)
            digest = hashlib.sha256(_encode(result).encode()).hexdigest()
        except (ValueError, TypeError, RecursionError):
            return False
        with self.links.store.db() as db:
            now = self.clock()
            row = db.execute("SELECT * FROM spi_bot_commands WHERE id=?", (identifier,)).fetchone()
            if not row or row["op"] != result["op"] or not row["attempts"]:
                return False
            if row["result_digest"]:
                return bool(row["result_digest"] == digest)
            if row["state"] == "held" or now >= row["expires"]:
                outcome = "late_result"
            elif not result["ok"]:
                outcome = cast("dict[str, str]", result["error"])["code"]
            else:
                data = cast("dict[str, object]", result["data"])
                try:
                    if row["op"] == LIST:
                        outcome = _lookup(db, self.links, row["episode"], data, now)
                    else:
                        outcome = _link(db, row, data, now)
                except (ValueError, TypeError):
                    return False
            done = outcome in {"found", "empty", "applied", "partial", "superseded"}
            db.execute(
                "UPDATE spi_bot_commands SET state=?,outcome=?,result_digest=?,"
                "settled=?,request=? WHERE id=?",
                (
                    "done" if done else "held",
                    outcome,
                    digest,
                    now,
                    None if done else row["request"],
                    identifier,
                ),
            )
            return True
