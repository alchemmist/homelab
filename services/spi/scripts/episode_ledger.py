"""Persist ordered offline SPI experiments, never production queue or publication state."""

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from services.spi.backend.episode_policy import Decision, Observation, simulate

BUSY_TIMEOUT = 5.0
FORMAT = "offline-spi-episode-v1"


def create(path: Path) -> str:
    """Reserve a new private file; never initialize or overwrite an existing database."""
    run_id = uuid4().hex
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    with closing(_open(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE experiment (format TEXT, run_id TEXT, size INTEGER) STRICT")
        db.execute("INSERT INTO experiment VALUES (?,?,0)", (FORMAT, run_id))
        db.execute(
            "CREATE TABLE receipt (seq INTEGER PRIMARY KEY, "
            "event TEXT NOT NULL, decision TEXT NOT NULL) STRICT"
        )
    return run_id


def _open(path: Path) -> sqlite3.Connection:
    """Refuse a missing or shared ledger instead of silently resetting a run."""
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        msg = "PRIVATE_LEDGER_REQUIRED"
        raise ValueError(msg)
    return sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, timeout=BUSY_TIMEOUT)


def _encode(item: Decision | Observation) -> str:
    """Compare canonical encodings, including receipt times and all identity fields."""
    return json.dumps(asdict(item), sort_keys=True, allow_nan=False)


def _history(db: sqlite3.Connection, run_id: str) -> tuple[list[Observation], list[str]]:
    """Fail closed on version drift and missing sequence numbers."""
    size = db.execute("SELECT count(*) FROM receipt").fetchone()[0]
    if db.execute("SELECT format, run_id, size FROM experiment").fetchall() != [
        (FORMAT, run_id, size)
    ]:
        msg = "EXPERIMENT_MISMATCH"
        raise ValueError(msg)
    events: list[Observation] = []
    previous = []
    for seq, event, decision in db.execute("SELECT seq,event,decision FROM receipt ORDER BY seq"):
        if seq != len(events):
            msg = "BROKEN_HISTORY"
            raise ValueError(msg)
        events.append(Observation(**json.loads(event)))
        previous.append(decision)
    return events, previous


def record(path: Path, run_id: str, offset: int, batch: list[Observation]) -> list[Decision]:
    """Atomically replay a bounded offline batch at its original zero-based receipt offset."""
    with closing(_open(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        events, previous = _history(db, run_id)
        if type(offset) is not int or not 0 <= offset <= len(events):
            msg = "INVALID_OFFSET"
            raise ValueError(msg)
        for seq, event in enumerate(batch, offset):
            if seq == len(events):
                events.append(event)
            elif _encode(events[seq]) != _encode(event):
                msg = "CONFLICTING_RECEIPT"
                raise ValueError(msg)
        decisions = simulate(events)
        for seq, decision in enumerate(decisions):
            encoded = _encode(decision)
            if seq >= len(previous):
                db.execute(
                    "INSERT INTO receipt VALUES (?,?,?)", (seq, _encode(events[seq]), encoded)
                )
            elif previous[seq] != encoded:
                msg = "DECISION_DRIFT"
                raise ValueError(msg)
        if len(events) > len(previous):
            db.execute("UPDATE experiment SET size=?", (len(events),))
        return decisions[offset : offset + len(batch)]
