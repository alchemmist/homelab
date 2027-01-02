"""One single-writer, full-sync durable outbox and result ledger per publisher."""

import os
import random
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from uuid import uuid4

from .contract import (
    ALERTS,
    FAILURES,
    LIMIT,
    OWNER,
    Intent,
    decode,
    digest,
    encode,
    mapping,
    require,
    validate_receipt,
)

TTL = 3600
FRESH = 300
WINDOW = {ALERTS: (3, 600), FAILURES: (1, 1800)}
DAY = 86400


def timestamp(t: float) -> str:
    """Use UTC microsecond event times for the bot's ordering fence."""
    return (
        datetime.fromtimestamp(t, UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def backoff(attempt: int) -> float:
    """Bound the missing-receipt retry rate even across restarts."""
    return float(min(300, 10 * 2 ** min(attempt, 5))) * random.SystemRandom().uniform(
        0.8, 1.2
    )


class Ledger:
    """Serialize short transactions, never the broker or SPI round trip."""

    def __init__(self, path: Path, lane: str) -> None:
        """Enforce database ownership even after a misconfigured restore."""
        require(lane in (ALERTS, FAILURES))
        self.path = path
        self.lane = lane
        self.bounded = os.getenv("BOUNDED_INTAKE") == "true"
        with closing(sqlite3.connect(path)) as db:
            require(db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS identity (
                    id INTEGER PRIMARY KEY CHECK(id=1), lane TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs (
                    seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, request TEXT UNIQUE NOT NULL,
                    incident TEXT NOT NULL, resolved INTEGER NOT NULL, source TEXT,
                    issued REAL NOT NULL, expires REAL NOT NULL, body BLOB,
                    state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                    due REAL NOT NULL, outcome TEXT, result BLOB, result_digest TEXT,
                    spi TEXT, spi_due REAL, spi_attempts INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS work ON jobs(state,due);
                CREATE INDEX IF NOT EXISTS ordering ON jobs(incident,seq);
                CREATE INDEX IF NOT EXISTS receipts ON jobs(spi,spi_due);
            """)
            db.execute("INSERT OR IGNORE INTO identity VALUES(1,?)", (lane,))
            require(db.execute("SELECT lane FROM identity").fetchone()[0] == lane)
            db.commit()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Acknowledge outside this context only after commit has succeeded."""
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def allow(
        self, db: sqlite3.Connection, item: Intent, now: float, last: sqlite3.Row | None
    ) -> bool:
        """Share capacity and rolling budgets across concurrent requests and restarts."""
        if self.lane == ALERTS:
            if (
                not item.source
                or mapping(item.alert["labels"]).get("severity") != "critical"
            ):
                return False
            if item.alert["status"] == "resolved":
                if not last or last["state"] == "held":
                    return False
            elif last:
                return False
        field = "endsAt" if item.alert["status"] == "resolved" else "startsAt"
        stamp = item.alert.get(field)
        if not isinstance(stamp, str) or not stamp:
            return False
        parsed = datetime.fromisoformat(stamp)
        if not parsed.tzinfo or not -60 <= now - parsed.timestamp() < FRESH:
            return False
        limit, span = WINDOW[self.lane]
        if (
            db.execute(
                "SELECT count(*) FROM jobs WHERE state='pending' AND expires>?", (now,)
            ).fetchone()[0]
            >= limit
        ):
            return False
        return item.alert["status"] == "resolved" or bool(
            db.execute(
                "SELECT count(*) FROM jobs WHERE issued>? AND resolved=0", (now - span,)
            ).fetchone()[0]
            < limit
        )

    def submit(self, items: list[Intent]) -> list[str]:
        """Persist a group atomically, retaining identity on any upstream retry."""
        ids = []
        with self.tx() as db:
            for item in items:
                existing = db.execute(
                    "SELECT id FROM jobs WHERE request=?", (item.request,)
                ).fetchone()
                if existing:
                    ids.append(existing[0])
                    continue
                last = db.execute(
                    "SELECT issued,resolved,id,state FROM jobs WHERE incident=? "
                    "ORDER BY seq DESC LIMIT 1",
                    (item.incident,),
                ).fetchone()
                resolved = item.alert["status"] == "resolved"
                if last and last["resolved"] and not resolved:
                    ids.append(last["id"])
                    continue
                now = time.time()
                if self.bounded and not self.allow(db, item, now, last):
                    continue
                ttl = FRESH if self.bounded else TTL
                issued = max(now, last["issued"] + 0.000002) if last else now
                require(issued < now + 30)
                uid = str(uuid4())
                body = encode(
                    {
                        "v": 1,
                        "id": uid,
                        "op": "postMessage",
                        "issued_at": timestamp(issued),
                        "expires_at": timestamp(issued + ttl),
                        "payload": {"body": {"chat_id": OWNER, "alert": item.alert}},
                    }
                )
                require(len(body) <= LIMIT)
                db.execute(
                    """INSERT INTO jobs(id,request,incident,resolved,source,issued,expires,body,due)
                              VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        uid,
                        item.request,
                        item.incident,
                        resolved,
                        item.source,
                        issued,
                        issued + ttl,
                        body,
                        now,
                    ),
                )
                ids.append(uid)
        return ids

    def maintain(self) -> None:
        """Hold ambiguous work even during outages. Scrub settled payloads before tombstones."""
        now = time.time()
        with self.tx() as db:
            db.execute(
                "UPDATE jobs SET state='held',outcome='missing' "
                "WHERE state='pending' AND expires<=?",
                (now,),
            )
            db.execute(
                "UPDATE jobs SET spi='held' WHERE spi='pending' AND issued<=?",
                (now - DAY,),
            )
            db.execute(
                """UPDATE jobs SET body=NULL,result=NULL,source=NULL WHERE state='done'
                          AND (spi IS NULL OR spi='done') AND body IS NOT NULL AND issued<?""",
                (now - DAY,),
            )
            db.execute(
                "DELETE FROM jobs WHERE state='done' AND body IS NULL AND issued<?",
                (now - 30 * DAY,),
            )

    def next_command(self) -> sqlite3.Row | None:
        """Reserve one attempt without allowing later updates to overtake it."""
        now = time.time()
        with self.tx() as db:
            job: sqlite3.Row | None = db.execute(
                """SELECT id,body,attempts FROM jobs j WHERE state='pending' AND due<=?
                AND expires>? AND NOT EXISTS (SELECT 1 FROM jobs p WHERE p.incident=j.incident
                AND p.seq<j.seq AND p.state!='done' AND (?=0 OR p.state='pending')) ORDER BY due,seq LIMIT 1""",
                (now, now, int(self.bounded)),
            ).fetchone()
            if job:
                db.execute(
                    "UPDATE jobs SET attempts=attempts+1,due=? WHERE id=?",
                    (now + backoff(job["attempts"]), job["id"]),
                )
            return job

    def record(self, obj: dict[str, object]) -> bool:
        """Commit the first result and its SPI obligation together. Do not clear late holds."""
        with self.tx() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (obj["id"],)).fetchone()
            require(row and row["attempts"] > 0)
            if row["result_digest"]:
                require(row["result_digest"] == digest(obj))
                return False
            if obj["status"] == HTTPStatus.OK:
                data = mapping(obj["data"])
                validate_receipt(data, row["incident"] if row["source"] else None)
                outcome = "sent" if data["copies"] else "no_copies"
            elif obj["ok"]:
                outcome = "accepted"
            else:
                outcome = str(mapping(obj["error"])["code"])
            state = (
                "done"
                if obj["status"] == HTTPStatus.OK and row["state"] == "pending"
                else "held"
            )
            db.execute(
                """UPDATE jobs SET result=?,result_digest=?,state=?,outcome=?,spi=?,spi_due=?
                   WHERE id=?""",
                (
                    encode(obj),
                    digest(obj),
                    state,
                    outcome,
                    "pending" if row["source"] else None,
                    time.time(),
                    obj["id"],
                ),
            )
        return True

    def next_receipt(self) -> tuple[str, dict[str, object]] | None:
        """Recreate exactly the same idempotent SPI call on lost acknowledgement."""
        now = time.time()
        with self.tx() as db:
            job = db.execute(
                """SELECT * FROM jobs j WHERE spi='pending' AND spi_due<=? AND issued>?
                AND NOT EXISTS (SELECT 1 FROM jobs p WHERE p.incident=j.incident AND p.seq<j.seq
                AND p.spi IN ('pending','held')) ORDER BY spi_due,seq LIMIT 1""",
                (now, now - DAY),
            ).fetchone()
            if not job:
                return None
            db.execute(
                "UPDATE jobs SET spi_attempts=spi_attempts+1,spi_due=? WHERE id=?",
                (now + backoff(job["spi_attempts"]), job["id"]),
            )
            result = decode(job["result"])
            return job["id"], {
                "version": 1,
                "source": job["source"],
                "alert": mapping(mapping(decode(job["body"])["payload"])["body"])[
                    "alert"
                ],
                "receipt": result["data"]
                if result["status"] == HTTPStatus.OK
                else {"error": {"code": job["outcome"]}},
            }

    def forwarded(self, uid: str) -> None:
        """Close only the SPI leg, not a held business command."""
        with self.tx() as db:
            db.execute(
                "UPDATE jobs SET spi='done' WHERE id=? AND spi='pending'", (uid,)
            )

    def status(self, uid: str) -> tuple[str, str | None]:
        """Monori mutation acknowledges only a receipt with actual copies."""
        with self.tx() as db:
            row = db.execute(
                "SELECT state,outcome FROM jobs WHERE id=?", (uid,)
            ).fetchone()
            return row[0], row[1]

    def gauges(self) -> dict[str, int]:
        """Private queue gauges with no incident or user labels."""
        with self.tx() as db:
            counts = dict(
                db.execute("""SELECT count(*) FILTER(WHERE state='pending') pending,
                count(*) FILTER(WHERE state='held') held,
                count(*) FILTER(WHERE spi='pending') spi_pending,
                count(*) FILTER(WHERE spi='held') spi_held,
                count(*) FILTER(WHERE outcome='uncertain') uncertain,
                count(*) FILTER(WHERE outcome='no_copies') no_copies,
                count(*) FILTER(WHERE outcome='accepted') accepted FROM jobs""").fetchone()
            )
            oldest = db.execute(
                "SELECT min(issued) FROM jobs WHERE state='pending' OR spi='pending'"
            ).fetchone()[0]
            counts["oldest_seconds"] = (
                max(0, int(time.time() - oldest)) if oldest else 0
            )
            return counts
