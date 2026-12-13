"""Synthetic offline SPI receipts; no provider, Kubernetes or publication clients."""

import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Barrier

import pytest

from services.spi.backend.episode_policy import Decision, Observation, simulate
from services.spi.scripts.episode_ledger import create, record

FIRST = Observation(
    "f1",
    "a",
    100,
    "firing",
    "medium",
    "cluster",
    "ns",
    "job",
    "owner",
    "uid",
    "exit",
    "evidence",
    "impact",
)
NEXT = replace(FIRST, marker="f2", episode="b", observed=110)
END = replace(FIRST, marker="r1", status="resolved", observed=120)


def test_restart_and_overlapping_batch(tmp_path: Path) -> None:
    path = tmp_path / "review.db"
    run = create(path)
    expected = simulate([FIRST, NEXT, END, FIRST])
    assert record(path, run, 0, [FIRST, NEXT]) == expected[:2]
    assert record(path, run, 1, [NEXT, END]) == expected[1:3]
    assert record(path, run, 3, [FIRST]) == [Decision("f1", "duplicate", "f1")]
    assert record(path, run, 0, [FIRST, NEXT, END, FIRST]) == expected
    assert [row.action for row in expected] == ["analyze", "timeline", "recovery", "duplicate"]


def test_ambiguous_marker_rolls_back_whole_batch(tmp_path: Path) -> None:
    path = tmp_path / "review.db"
    run = create(path)
    record(path, run, 0, [FIRST])
    with pytest.raises(ValueError, match="CONFLICTING_MARKER"):
        record(path, run, 1, [NEXT, replace(FIRST, severity="critical")])
    assert record(path, run, 1, [END]) == [Decision("r1", "recovery", "f1")]


def test_fence_changed_run_and_gaps(tmp_path: Path) -> None:
    path = tmp_path / "review.db"
    run = create(path)
    with pytest.raises(FileExistsError):
        create(path)
    with pytest.raises(ValueError, match="INVALID_OFFSET"):
        record(path, run, 1, [FIRST])
    with pytest.raises(ValueError, match="EXPERIMENT_MISMATCH"):
        record(path, create(tmp_path / "other.db"), 0, [FIRST])
    assert record(path, run, 0, [FIRST]) == simulate([FIRST])


def test_busy_writer_stops_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "review.db"
    run = create(path)
    monkeypatch.setattr("services.spi.scripts.episode_ledger.BUSY_TIMEOUT", 0.0)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError) as error:
            record(path, run, 0, [FIRST])
        assert error.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
    assert record(path, run, 0, [NEXT]) == simulate([NEXT])


@pytest.mark.parametrize("same", [True, False])
def test_concurrent_retries(tmp_path: Path, *, same: bool) -> None:
    path = tmp_path / "review.db"
    run = create(path)
    barrier = Barrier(2)

    def attempt(event: Observation) -> str:
        try:
            return record(path, run, 0, [event])[0].marker
        except ValueError as exc:
            return str(exc)

    def race(event: Observation) -> str | None:
        barrier.wait(timeout=5)
        try:
            return attempt(event)
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            return None

    events = [FIRST, FIRST if same else NEXT]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(race, events))
    if None in results:
        index = results.index(None)
        results[index] = attempt(events[index])
    if same:
        assert results == ["f1", "f1"]
    else:
        assert results in (["f1", "CONFLICTING_RECEIPT"], ["CONFLICTING_RECEIPT", "f2"])
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM receipt").fetchone() == (1,)


@pytest.mark.parametrize(
    ("edit", "error"),
    [
        ("DELETE FROM receipt", "EXPERIMENT_MISMATCH"),
        ("UPDATE receipt SET decision='changed'", "DECISION_DRIFT"),
        ("UPDATE receipt SET seq=4", "BROKEN_HISTORY"),
    ],
)
def test_refuse_damaged_history(tmp_path: Path, edit: str, error: str) -> None:
    path = tmp_path / "review.db"
    run = create(path)
    record(path, run, 0, [FIRST])
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(edit)
    with pytest.raises(ValueError, match=error):
        record(path, run, 1, [NEXT])


def test_late_recovery_does_not_close_escalation(tmp_path: Path) -> None:
    path = tmp_path / "review.db"
    run = create(path)
    urgent = replace(NEXT, severity="critical")
    record(path, run, 0, [FIRST])
    assert record(path, run, 1, [urgent, END]) == [
        Decision("f2", "analyze", "f2"),
        Decision("r1", "recovery", "f1"),
    ]
    close = replace(urgent, marker="r2", status="resolved")
    assert record(path, run, 3, [close]) == [Decision("r2", "recovery", "f2")]


def test_failed_second_insert_leaves_no_partial_receipt(tmp_path: Path) -> None:
    path = tmp_path / "review.db"
    run = create(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TRIGGER interrupt BEFORE INSERT ON receipt WHEN NEW.seq=1 "
            "BEGIN SELECT RAISE(ABORT,'interrupted'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        record(path, run, 0, [FIRST, NEXT])
    assert record(path, run, 0, [NEXT]) == [Decision("f2", "analyze", "f2")]


def test_restrictive_umask_preserves_owner_access(tmp_path: Path) -> None:
    path = tmp_path / "review.db"
    previous = os.umask(0o277)
    try:
        create(path)
    finally:
        os.umask(previous)
    assert path.stat().st_mode & 0o777 == 0o600


def test_private_file_required(tmp_path: Path) -> None:
    path = tmp_path / "review.db"
    run = create(path)
    alias = tmp_path / "alias"
    alias.symlink_to(path)
    with pytest.raises(ValueError, match="PRIVATE_LEDGER_REQUIRED"):
        record(alias, run, 0, [FIRST])
    path.chmod(0o640)
    with pytest.raises(ValueError, match="PRIVATE_LEDGER_REQUIRED"):
        record(path, run, 0, [FIRST])
    path.unlink()
    with pytest.raises(ValueError, match="PRIVATE_LEDGER_REQUIRED"):
        record(path, run, 0, [FIRST])
    assert not path.exists()


def test_priority_mix_across_restart(tmp_path: Path) -> None:
    path = tmp_path / "review.db"
    run = create(path)
    severities = ["high"] * 209 + ["critical"] * 62 + ["unknown"]
    observations = [
        replace(FIRST, marker=f"m-{i}", episode=f"e-{i}", severity=level, observed=100 + i)
        for i, level in enumerate(severities)
    ]
    split = len(severities) // 2
    before = record(path, run, 0, observations[:split])
    after = record(path, run, split, observations[split:])
    assert before + after == [
        Decision(event.marker, "analyze", event.marker) for event in observations
    ]
