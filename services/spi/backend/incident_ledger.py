"""Transactional shadow projection. Never read or submit production delivery work."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from services.spi.backend.incident_shadow import POLICY, RECOVERY_GAP, Decision, classify
else:
    from incident_shadow import POLICY, RECOVERY_GAP, Decision, classify

SCHEMA = """
CREATE TABLE IF NOT EXISTS shadow_gaps (
    batch_id TEXT PRIMARY KEY, observed REAL NOT NULL, signals INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS shadow_gap_time ON shadow_gaps(observed);
CREATE TABLE IF NOT EXISTS shadow_incidents (
    incident_id TEXT PRIMARY KEY, scope TEXT NOT NULL, priority TEXT NOT NULL,
    reason TEXT NOT NULL, policy TEXT NOT NULL, name TEXT NOT NULL,
    revision INTEGER NOT NULL, state TEXT NOT NULL, started REAL NOT NULL,
    observed REAL NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS shadow_incident_scope ON shadow_incidents(scope,state);
CREATE INDEX IF NOT EXISTS shadow_incident_state ON shadow_incidents(state,observed);
CREATE TABLE IF NOT EXISTS shadow_members (
    episode TEXT PRIMARY KEY, incident_id TEXT REFERENCES shadow_incidents(incident_id),
    resolved INTEGER NOT NULL, observed REAL NOT NULL);
CREATE INDEX IF NOT EXISTS shadow_active_members ON shadow_members(incident_id,resolved);
CREATE INDEX IF NOT EXISTS shadow_member_seen ON shadow_members(resolved,observed);
CREATE TABLE IF NOT EXISTS shadow_expiry (
    episode TEXT PRIMARY KEY REFERENCES shadow_members(episode), expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS shadow_recovery (
    incident_id TEXT PRIMARY KEY REFERENCES shadow_incidents(incident_id),
    checked REAL NOT NULL, status TEXT NOT NULL, since REAL, probe REAL, readiness REAL);
CREATE TABLE IF NOT EXISTS shadow_decisions (
    event_key TEXT PRIMARY KEY, incident_id TEXT REFERENCES shadow_incidents(incident_id),
    revision INTEGER NOT NULL, action TEXT NOT NULL, priority TEXT NOT NULL,
    reason TEXT NOT NULL, policy TEXT NOT NULL, observed REAL NOT NULL);
CREATE INDEX IF NOT EXISTS shadow_decision_action ON shadow_decisions(action);
CREATE TABLE IF NOT EXISTS shadow_intents (
    request_id TEXT PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES shadow_incidents(incident_id),
    revision INTEGER NOT NULL, action TEXT NOT NULL, created REAL NOT NULL,
    UNIQUE(incident_id,revision));
"""

UNSEEN_AFTER = 12 * 3600 + 300
PAGE_SIZE = 10
MAX_OFFSET = 100000
PRIORITIES = ("P0", "P1", "P2", "P3", "Info", "review")


def scope_key(event: dict[str, object], labels: dict[str, str], decision: Decision) -> str:
    """Keep urgent and ambiguous events independent; never trust names as node UIDs."""
    scope = [
        event.get("source"),
        labels.get("prometheus"),
        labels.get("cluster"),
        labels.get("namespace"),
        labels["alertname"],
        decision.version,
        decision.priority,
    ]
    identity = event["episode"]
    if decision.priority == "P2" and labels.get("prometheus"):
        if (
            decision.reason == "probe"
            and labels["alertname"].startswith("SocratService")
            and labels.get("service_id")
            and labels.get("instance")
        ):
            identity = [labels["service_id"], labels["instance"]]
        elif decision.reason == "node" and labels.get("node_uid"):
            identity = labels["node_uid"]
    return hashlib.sha256(json.dumps([scope, identity], sort_keys=True).encode()).hexdigest()


def transition(
    c: sqlite3.Connection,
    event: dict[str, object],
    labels: dict[str, str],
    now: float,
    decision: Decision,
) -> tuple[str | None, int, str]:
    """Apply one episode transition and return its ledger outcome."""
    episode = event["episode"]
    member = c.execute(
        "SELECT incident_id,resolved FROM shadow_members WHERE episode=?", (episode,)
    ).fetchone()
    if member and member["resolved"]:
        return member["incident_id"], 0, "late"
    if event["status"] == "resolved":
        if not member:
            c.execute("INSERT INTO shadow_members VALUES(?,NULL,1,?)", (episode, now))
            return None, 0, "unmatched"
        incident_id = member["incident_id"]
        c.execute("UPDATE shadow_members SET resolved=1,observed=? WHERE episode=?", (now, episode))
        remaining = c.execute(
            "SELECT 1 FROM shadow_members WHERE incident_id=? AND resolved=0 LIMIT 1",
            (incident_id,),
        ).fetchone()
        state = "open" if remaining else "recovering"
        c.execute(
            (
                "UPDATE shadow_incidents SET state=?,revision=revision+1,"
                "observed=? WHERE incident_id=?"
            ),
            (state, now, incident_id),
        )
        revision = c.execute(
            "SELECT revision FROM shadow_incidents WHERE incident_id=?", (incident_id,)
        ).fetchone()[0]
        return incident_id, revision, "update" if remaining else "recovery-pending"
    scope = scope_key(event, labels, decision)
    current = c.execute(
        """SELECT incident_id,revision,state FROM shadow_incidents
        WHERE scope=? AND state IN ('open','recovering')
        ORDER BY state,observed DESC,incident_id LIMIT 1""",
        (scope,),
    ).fetchone()
    if current:
        incident_id = current["incident_id"]
        revision = current["revision"] + 1
        c.execute(
            "UPDATE shadow_incidents SET state='open',revision=?,observed=? WHERE incident_id=?",
            (revision, now, incident_id),
        )
        if current["state"] == "recovering":
            c.execute("DELETE FROM shadow_recovery WHERE incident_id=?", (incident_id,))
        action = "update"
    else:
        incident_id = str(uuid.uuid4())
        revision = 1
        name = labels["alertname"]
        if not re.fullmatch("[a-zA-Z_:][a-zA-Z0-9_:]{0,127}", name):
            name = "Unclassified"
        c.execute(
            (
                "INSERT INTO shadow_incidents(incident_id,scope,priority,reason,"
                "policy,name,revision,state,started,observed) VALUES(?,?,?,?,?,?,1,"
                "'open',?,?)"
            ),
            (
                incident_id,
                scope,
                decision.priority,
                decision.reason,
                decision.version,
                name,
                now,
                now,
            ),
        )
        action = "open" if decision.priority in {"P0", "P1"} else "timeline"
    c.execute("INSERT INTO shadow_members VALUES(?,?,0,?)", (episode, incident_id, now))
    return incident_id, revision, action


def _expiry(c: sqlite3.Connection, event: dict[str, object]) -> None:
    """Keep firing deadlines for review only, including updates from repeats."""
    ends = event.get("endsAt")
    if event["status"] == "firing" and isinstance(ends, str):
        c.execute(
            """INSERT INTO shadow_expiry(episode,expires) VALUES(?,?)
            ON CONFLICT(episode) DO UPDATE SET expires=excluded.expires""",
            (event["episode"], datetime.fromisoformat(ends).timestamp()),
        )


def observe(c: sqlite3.Connection, event: dict[str, object], now: float) -> None:
    """Consume only existing normalized events under the serialized intake transaction."""
    labels = cast("dict[str,str]", event["labels"])
    if c.execute(
        "SELECT 1 FROM shadow_decisions WHERE event_key=?", (event["event_key"],)
    ).fetchone():
        if event["status"] == "firing":
            c.execute(
                "UPDATE shadow_members SET observed=? WHERE episode=? AND resolved=0",
                (now, event["episode"]),
            )
            _expiry(c, event)
        return
    decision = classify(labels["alertname"], labels.get("severity", ""))
    iid, revision, action = transition(c, event, labels, now, decision)
    _expiry(c, event)
    c.execute(
        "INSERT INTO shadow_decisions VALUES(?,?,?,?,?,?,?,?)",
        (
            event["event_key"],
            iid,
            revision,
            action,
            decision.priority,
            decision.reason,
            decision.version,
            now,
        ),
    )
    if action == "open":
        c.execute(
            "INSERT INTO shadow_intents VALUES(?,?,?,?,?)",
            (str(uuid.uuid4()), iid, revision, action, now),
        )


def project_batch(c: sqlite3.Connection, events: list[dict[str, object]], now: float) -> None:
    """Never turn a failed shadow decision into a retry of the original webhook."""
    c.execute("SAVEPOINT shadow_projection")
    try:
        for event in events:
            observe(c, event, now)
    except (sqlite3.Error, TypeError, KeyError, ValueError, AttributeError, OverflowError, OSError):
        c.execute("ROLLBACK TO SAVEPOINT shadow_projection")
        c.execute("INSERT INTO shadow_gaps VALUES(?,?,?)", (str(uuid.uuid4()), now, len(events)))
    c.execute("RELEASE SAVEPOINT shadow_projection")


def summary(c: sqlite3.Connection, offset: int = 0) -> dict[str, object]:
    """Bound the operator DTO. Never return event payloads, recipient IDs or label maps."""
    if type(offset) is not int or not 0 <= offset <= MAX_OFFSET:
        msg = "Invalid incident offset"
        raise ValueError(msg)
    rows = c.execute(
        """SELECT i.incident_id,i.name,i.revision,i.priority,i.reason,i.state,i.started,i.policy,
        (SELECT count(*) FROM shadow_members m WHERE m.incident_id=i.incident_id
        AND m.resolved=0) AS members,
        (SELECT max(observed) FROM shadow_members m WHERE m.incident_id=i.incident_id) AS last_seen
        FROM shadow_incidents i WHERE i.state!='resolved'
        ORDER BY CASE WHEN i.state='open' THEN 0 ELSE 1 END,
        CASE i.priority WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 WHEN 'review' THEN 2
        WHEN 'P2' THEN 3 WHEN 'P3' THEN 4 ELSE 5 END,
        i.started DESC,i.incident_id LIMIT ? OFFSET ?""",
        (PAGE_SIZE + 1, offset),
    ).fetchall()
    return {
        "gaps": c.execute("SELECT count(*) FROM shadow_gaps").fetchone()[0],
        "mode": "shadow",
        "policy": POLICY["version"],
        "items": [dict(row) for row in rows[:PAGE_SIZE]],
        "more": len(rows) > PAGE_SIZE,
        "offset": offset,
    }


def metrics(c: sqlite3.Connection) -> list[str]:
    """Expose aggregate incident counts by state and priority."""
    counts = {
        (row["state"], row["priority"]): row["n"]
        for row in c.execute(
            "SELECT state,priority,count(*) AS n FROM shadow_incidents GROUP BY state,priority"
        ).fetchall()
    }
    lines = [
        (
            f'socrat_spi_shadow_incidents{{priority="{priority}",'
            f'state="{state}"}} {counts.get((state, priority), 0)}'
        )
        for state in ("open", "recovering", "resolved")
        for priority in PRIORITIES
    ]
    total = c.execute("SELECT count(*) FROM shadow_intents").fetchone()[0]
    lines.append(f"socrat_spi_shadow_candidate_opens {total}")
    gaps = c.execute("SELECT count(*) FROM shadow_gaps").fetchone()[0]
    lines.append(f"socrat_spi_shadow_failed_batches {gaps}")
    lines.extend(_reconciliation_metrics(c, time.time()))
    return lines


def _reconciliation_metrics(c: sqlite3.Connection, now: float) -> list[str]:
    """Project silence and stale checks as operator work, never as positive health."""
    active = c.execute(
        """SELECT coalesce(min(m.observed),?) AS oldest,
        count(CASE WHEN m.observed<? THEN 1 END) AS unseen,
        count(CASE WHEN e.expires<=? THEN 1 END) AS expired
        FROM shadow_members m LEFT JOIN shadow_expiry e ON m.episode=e.episode
        WHERE m.resolved=0""",
        (now, now - UNSEEN_AFTER, now),
    ).fetchone()
    rows = c.execute(
        """SELECT CASE WHEN r.checked IS NULL THEN 'pending'
        WHEN r.checked<? OR r.probe<? OR r.readiness<? THEN 'stale'
        WHEN r.since<=(SELECT max(observed) FROM shadow_gaps) THEN 'unknown'
        ELSE r.status END AS health, count(*) AS n, min(i.observed) AS oldest
        FROM shadow_incidents i LEFT JOIN shadow_recovery r ON r.incident_id=i.incident_id
        WHERE i.state='recovering' GROUP BY health""",
        (now - RECOVERY_GAP,) * 3,
    ).fetchall()
    counts = {row["health"]: row["n"] for row in rows}
    oldest = min((row["oldest"] for row in rows), default=now)
    return [
        f"socrat_spi_shadow_unseen_members {active['unseen']}",
        f"socrat_spi_shadow_expired_members {active['expired']}",
        f"socrat_spi_shadow_oldest_active_seconds {max(0, int(now - active['oldest']))}",
        f"socrat_spi_shadow_oldest_recovering_seconds {max(0, int(now - oldest))}",
        *[
            f'socrat_spi_shadow_recovery{{status="{status}"}} {counts.get(status, 0)}'
            for status in (
                "pending",
                "verifying",
                "unknown",
                "firing",
                "unseen",
                "expired",
                "stale",
            )
        ],
    ]
