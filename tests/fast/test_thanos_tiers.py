"""Retention must be gated by a complete, readable successor, never by age alone.

Production anchors block windows to real time, so the fake clock
sits far ahead of the frozen windows written in each case; every case
then shifts its window age_days relative to that clock.
NEAR_EXPIRY_AGE_DAYS is one day past the guard, so the cold hour is
too old to endorse retiring its 5m parent.
"""

import importlib.util
import json
import sys
import types
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

FILES_DIR = Path(__file__).resolve().parents[2] / "charts/thanos/files"


def load(name: str) -> types.ModuleType:
    """Load one chart file by name, keeping its sibling imports resolvable."""
    spec = importlib.util.spec_from_file_location(name, FILES_DIR / f"{name}.py")
    if spec is None or spec.loader is None:
        msg = f"Chart module {name} is not loadable"
        raise RuntimeError(msg)
    module = importlib.util.module_from_spec(spec)
    previous = sys.modules.get(name)
    sys.modules[name] = module
    sys.path.insert(0, str(FILES_DIR))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
        if previous is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous
    return module


TIER = load("tier")

WARM_BLOCK = "01M7ZFFHBY4QFR15BTCFKQQ6E6"
FIVE_BLOCK = "01M7ZFFHBY4QFR15BTCFKQQ6E7"
HOUR_BLOCK = "01M7ZFFHBY4QFR15BTCFKQQ6E8"
WARM_STORE = "thanos-store"
COLD_STORE = "thanos-store-1h"
DELETION_MARK = "/deletion-mark.json"
NO_COMPACT_MARK = "/no-compact-mark.json"
NO_DOWNSAMPLE_MARK = "/no-downsample-mark.json"
RAW_RESOLUTION = 0
SAMPLE_COUNT = 100
WINDOW_SPAN = TIER.DAY
FAKE_NOW_DAYS = 20_000
FAKE_NOW_SECONDS = FAKE_NOW_DAYS * TIER.DAY // 1_000
RETRY_AFTER_REFUSAL = 2
ONE_BLOCK = 1


def block(ulid: str, resolution: int, age_days: int, sources: list[str]) -> dict[str, object]:
    """Build one warm block whose window ends age_days before the fake clock."""
    end = FAKE_NOW_DAYS * TIER.DAY - age_days * TIER.DAY
    return {
        "ulid": ulid,
        "minTime": end - WINDOW_SPAN,
        "maxTime": end,
        "thanos": {"labels": {"cluster": "x"}, "downsample": {"resolution": resolution}},
        "compaction": {"sources": sources},
        "stats": {"numSamples": SAMPLE_COUNT},
    }


class FakeBucket:
    """An in-memory warm bucket answering the calls the retention cascade makes."""

    def __init__(self, documents: list[dict[str, object]]) -> None:
        """Index one metadata document per warm block under its ULID prefix."""
        self.files: dict[str, bytes] = {
            str(doc["ulid"]) + "/meta.json": json.dumps(doc).encode() for doc in documents
        }

    def listing(self, prefix: str = "", *, groups: bool = False) -> Mapping[str, int]:
        """Report the block prefixes, with zero sizes when listing common prefixes."""
        del prefix
        names = sorted({key.split("/")[0] for key in self.files if key.endswith("/meta.json")})
        if groups:
            return {name + "/": 0 for name in names}
        return {name + "/meta.json": len(self.files[name + "/meta.json"]) for name in names}

    def read(
        self,
        key: str = "",
        *,
        method: str = "GET",
        absent: bool = False,
        payload: bytes | None = None,
    ) -> bytes | None:
        """Store a payload when one is supplied, otherwise return the stored object bytes."""
        del absent, method
        if payload is not None:
            self.files[key] = payload
        return self.files.get(key)


def serves(*, store: str, readable: bool, successor: dict[str, object]) -> bool:
    """Answer a Store readback only for the resolution that store serves."""
    if not readable:
        return False
    served = TIER.FIVE if store == WARM_STORE else TIER.HOUR
    return bool(TIER.resolution(successor) == served)


def build_case(
    age_days: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    readable: bool = True,
    mismatched_labels: bool = False,
) -> FakeBucket:
    """Stage raw, 5m and hour blocks sharing one window, plus the cold copy on disk."""
    raw = block(WARM_BLOCK, RAW_RESOLUTION, age_days, [WARM_BLOCK])
    five = block(FIVE_BLOCK, TIER.FIVE, age_days, [WARM_BLOCK])
    hour = block(HOUR_BLOCK, TIER.HOUR, age_days, [WARM_BLOCK, FIVE_BLOCK])
    if mismatched_labels:
        hour["thanos"] = {"labels": {"cluster": "other"}, "downsample": {"resolution": TIER.HOUR}}
    bucket = FakeBucket([raw, five, hour])
    cold = tmp_path / HOUR_BLOCK
    (cold / "chunks").mkdir(parents=True)
    (cold / "chunks/000001").write_bytes(b"chunk")
    (cold / "index").write_bytes(b"index")
    (cold / "meta.json").write_bytes(json.dumps(hour).encode())
    inventories = {WARM_STORE: {FIVE_BLOCK: five}, COLD_STORE: {HOUR_BLOCK: hour}}
    monkeypatch.setattr(TIER.time, "time", lambda: FAKE_NOW_SECONDS)
    monkeypatch.setattr(TIER, "loaded", lambda store: inventories[store])
    monkeypatch.setattr(
        TIER,
        "serves",
        lambda store, successor, _source: serves(
            store=store, readable=readable, successor=successor
        ),
    )
    return bucket


def marked(bucket: FakeBucket, ulid: str, mark: str) -> bool:
    """Report whether one retention marker was written for a block."""
    return ulid + mark in bucket.files


MARKS = (DELETION_MARK, NO_COMPACT_MARK, NO_DOWNSAMPLE_MARK)
NEAR_EXPIRY_AGE_DAYS = 730 - TIER.EXPIRY_SLACK_DAYS + ONE_BLOCK
READABLE = True
REFUSED = False
MATCHING = False
MISMATCHED = True


@dataclass(frozen=True)
class Outcome:
    """One matrix row: the staged Store state and the marks that state should produce."""

    readable: bool
    mismatched_labels: bool
    marks: frozenset[str]


SUPPRESSION_PAIR = frozenset({FIVE_BLOCK + NO_COMPACT_MARK, FIVE_BLOCK + NO_DOWNSAMPLE_MARK})
RAW_MARKS = frozenset({WARM_BLOCK + DELETION_MARK})
FIVE_MARKS = frozenset({FIVE_BLOCK + DELETION_MARK})


@pytest.mark.parametrize(
    ("age_days", "outcome"),
    [
        pytest.param(4, Outcome(READABLE, MATCHING, SUPPRESSION_PAIR)),
        pytest.param(5, Outcome(READABLE, MATCHING, RAW_MARKS | SUPPRESSION_PAIR)),
        pytest.param(89, Outcome(READABLE, MATCHING, RAW_MARKS | SUPPRESSION_PAIR)),
        pytest.param(90, Outcome(READABLE, MATCHING, RAW_MARKS | FIVE_MARKS)),
        pytest.param(91, Outcome(REFUSED, MATCHING, frozenset())),
        pytest.param(91, Outcome(READABLE, MISMATCHED, RAW_MARKS)),
        pytest.param(NEAR_EXPIRY_AGE_DAYS, Outcome(READABLE, MATCHING, RAW_MARKS)),
    ],
)
def test_marks_require_age_a_complete_successor_and_a_readable_copy(
    age_days: int,
    outcome: Outcome,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dry run writes nothing, and an apply run marks only the blocks that qualified.

    Past the expiry guard the cold hour can endorse neither a 5m
    deletion nor a release, so with no attestation the warm blocks
    stay unmarked.
    """
    bucket = build_case(
        age_days,
        tmp_path,
        monkeypatch,
        readable=outcome.readable,
        mismatched_labels=outcome.mismatched_labels,
    )
    TIER.tiers(bucket, tmp_path, set(), apply=False)
    assert not any(key.endswith(mark) for key in bucket.files for mark in MARKS)
    TIER.tiers(bucket, tmp_path, set(), apply=True)
    assert {key for key in bucket.files if key.endswith(MARKS)} == set(outcome.marks)


def test_an_attested_copy_releases_the_hour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the hour-copy receipt lets the cascade release the warm hour block."""
    bucket = build_case(TIER.FIVE_RETENTION_DAYS, tmp_path, monkeypatch)
    TIER.tiers(bucket, tmp_path, set(), apply=True)
    assert marked(bucket, HOUR_BLOCK, DELETION_MARK) is False
    TIER.tiers(bucket, tmp_path, {HOUR_BLOCK}, apply=True)
    assert marked(bucket, HOUR_BLOCK, DELETION_MARK) is True
    assert marked(bucket, WARM_BLOCK, DELETION_MARK) is True
    assert marked(bucket, FIVE_BLOCK, DELETION_MARK) is True


def test_a_near_expiry_hour_suppresses_without_retiring_the_successor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An hourly copy near its own expiry must not be the reason to retire a 5m block."""
    bucket = build_case(NEAR_EXPIRY_AGE_DAYS, tmp_path, monkeypatch)
    TIER.tiers(bucket, tmp_path, {HOUR_BLOCK}, apply=True)
    assert marked(bucket, FIVE_BLOCK, DELETION_MARK) is False
    assert marked(bucket, FIVE_BLOCK, NO_COMPACT_MARK) is True
    assert marked(bucket, FIVE_BLOCK, NO_DOWNSAMPLE_MARK) is True
    assert marked(bucket, HOUR_BLOCK, DELETION_MARK) is True


def test_gaps_and_unrelated_lineage_leave_the_window_uncovered() -> None:
    """Coverage needs the full range and the real source lineage, not an adjacent block."""
    raw = block(WARM_BLOCK, RAW_RESOLUTION, ONE_BLOCK, [WARM_BLOCK])
    five = block(FIVE_BLOCK, TIER.FIVE, ONE_BLOCK, [WARM_BLOCK])
    five["minTime"] = int(str(five["minTime"])) + ONE_BLOCK
    assert not TIER.encloses(five, raw, TIER.FIVE)
    five["minTime"] = raw["minTime"]
    five["compaction"] = {"sources": [HOUR_BLOCK]}
    assert not TIER.encloses(five, raw, TIER.FIVE)


def test_store_refusal_is_retried_before_reading_inventory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused inventory connection is retried once before the cascade gives up."""
    calls: list[str] = []

    def read(url: str) -> dict[str, object]:
        calls.append(url)
        if len(calls) == ONE_BLOCK:
            raise TIER.URLError(ConnectionRefusedError())
        return {"blocks": [{"ulid": "loaded"}]}

    monkeypatch.setattr(TIER, "get", read)
    monkeypatch.setattr(TIER.time, "sleep", lambda *_arguments: None)
    assert TIER.loaded("store") == {"loaded": {"ulid": "loaded"}}
    assert len(calls) == RETRY_AFTER_REFUSAL
