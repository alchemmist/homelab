"""Reconcile shadow recoveries using two trusted in-process readers, never webhook data."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable

    from services.spi.backend.core import Store
    from services.spi.backend.incident_shadow import RECOVERY_GAP, RECOVERY_WINDOW
else:
    from incident_shadow import RECOVERY_GAP, RECOVERY_WINDOW

BATCH_SIZE = 50
type State = Literal["healthy", "firing", "unseen", "expired", "unknown"]

ELIGIBLE = """SELECT i.incident_id,i.revision,i.observed,r.checked,r.since,r.probe,r.readiness,
    (SELECT max(observed) FROM shadow_gaps) AS last_gap
    FROM shadow_incidents i LEFT JOIN shadow_recovery r ON r.incident_id=i.incident_id
    WHERE i.state='recovering'
    AND EXISTS (SELECT 1 FROM shadow_members m WHERE m.incident_id=i.incident_id)
    AND NOT EXISTS (SELECT 1 FROM shadow_members m
                    WHERE m.incident_id=i.incident_id AND m.resolved=0)
    AND NOT EXISTS (SELECT 1 FROM shadow_incidents other
                    WHERE other.scope=i.scope AND other.state='open')"""


@dataclass(frozen=True)
class Target:
    """One exact incident generation, including all its members."""

    incident_id: str
    revision: int


@dataclass(frozen=True)
class Reading:
    """A complete assessment bound to its independent source and actual sample time."""

    target: Target
    source: Literal["probe", "readiness"]
    at: float
    state: State


def _read(reader: Callable[[Target], Reading | None], target: Target) -> Reading | None:
    """Treat unavailable or undecodable telemetry as unknown."""
    try:
        return reader(target)
    except (OSError, ValueError):
        return None


def _status(sample: Reading | None, target: Target, source: str, after: float, now: float) -> str:
    """Require fresh, post-transition, source-specific evidence for the entire target."""
    if (
        not isinstance(sample, Reading)
        or sample.target != target
        or sample.source != source
        or type(sample.at) not in (int, float)
        or not after < sample.at <= now
        or now - sample.at > RECOVERY_GAP
        or sample.state not in ("healthy", "firing", "unseen", "expired")
    ):
        return "unknown"
    return sample.state


def _record(
    c: sqlite3.Connection, target: Target, probe: Reading | None, readiness: Reading | None
) -> bool:
    """Recheck membership under the intake lock before advancing a durable window."""
    row = c.execute(
        ELIGIBLE + " AND i.incident_id=? AND i.revision=?",
        (target.incident_id, target.revision),
    ).fetchone()
    if row is None:
        return False
    now = time.time()
    since = row["since"]
    after = row["observed"]
    if row["last_gap"] is not None:
        after = max(after, row["last_gap"])
    if since is None and row["checked"] is not None:
        after = max(after, row["checked"])
    states = (
        _status(probe, target, "probe", after, now),
        _status(readiness, target, "readiness", after, now),
    )
    first = second = None
    if states != ("healthy", "healthy") or probe is None or readiness is None:
        status = next((s for s in ("firing", "expired", "unseen") if s in states), "unknown")
        since = None
    else:
        status = "verifying"
        first, second = probe.at, readiness.at
        if (
            since is None
            or since <= after
            or not 0 <= now - row["checked"] <= RECOVERY_GAP
            or not 0 <= first - row["probe"] <= RECOVERY_GAP
            or not 0 <= second - row["readiness"] <= RECOVERY_GAP
        ):
            since = now
        if min(first, second) - since >= RECOVERY_WINDOW:
            _resolve(c, target, now)
            status = "resolved"
    c.execute(
        """INSERT INTO shadow_recovery(incident_id,checked,status,since,probe,readiness)
        VALUES(?,?,?,?,?,?) ON CONFLICT(incident_id) DO UPDATE SET
        checked=excluded.checked,status=excluded.status,since=excluded.since,
        probe=excluded.probe,readiness=excluded.readiness""",
        (target.incident_id, now, status, since, first, second),
    )
    return status == "resolved"


def _resolve(c: sqlite3.Connection, target: Target, now: float) -> None:
    """Record one terminal decision without creating even a candidate delivery."""
    c.execute(
        "UPDATE shadow_incidents SET state='resolved',revision=revision+1,observed=? "
        "WHERE incident_id=?",
        (now, target.incident_id),
    )
    c.execute(
        """INSERT INTO shadow_decisions
        SELECT ?,incident_id,revision,'resolve',priority,'verified-recovery',policy,observed
        FROM shadow_incidents WHERE incident_id=?""",
        ("recovery:" + target.incident_id, target.incident_id),
    )


def reconcile(
    store: Store,
    *,
    probe: Callable[[Target], Reading | None],
    readiness: Callable[[Target], Reading | None],
) -> int:
    """Check a bounded page, oldest check first; readers must be independently authorized."""
    if not store.incident_shadow:
        return 0
    with store.read_db() as c:
        rows = c.execute(
            ELIGIBLE + " ORDER BY r.checked IS NOT NULL,r.checked,i.observed,i.incident_id LIMIT ?",
            (BATCH_SIZE,),
        ).fetchall()
    resolved = 0
    for row in rows:
        target = Target(row["incident_id"], row["revision"])
        first = second = None
        try:
            if probe is not readiness:
                first = _read(probe, target)
                second = _read(readiness, target)
        finally:
            with store.db(intake=True) as writer:
                resolved += _record(writer, target, first, second)
    return resolved
