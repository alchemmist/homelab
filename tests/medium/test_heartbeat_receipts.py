"""Exercise the isolated fallback receipt contract with synthetic receiver timestamps."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.heartbeat_receipts import audit

START = 1797206400
ROOT = Path(__file__).resolve().parents[2]


def _ticks(paths: list[str]) -> list[dict[str, int]]:
    rows = [{"at": START + offset} for offset in range(0, 421, 30)]
    for row in rows[::2]:
        for path in ("primary", "monitor"):
            if path not in paths or row["at"] in {START, START + 360}:
                row[path] = row["at"]
    return rows


def _receipts(path: str) -> list[dict[str, object]]:
    return [
        {"path": path, "event": event, "observed": START + second, "received": START + second + lag}
        for event, second, lag in (("firing", 270, 7), ("recovery", 360, 4))
    ]


@pytest.mark.parametrize("paths", [["primary"], ["monitor"], ["primary", "monitor"]])
def test_bound_firing_and_recovery(paths: list[str]) -> None:
    receipts = [row for path in paths for row in _receipts(path)]
    trial = {"ticks": _ticks(paths), "receipts": receipts, "withheld": paths}
    result = subprocess.run(
        [sys.executable, "-m", "scripts.heartbeat_receipts"],
        cwd=ROOT,
        input=json.dumps(trial),
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    report = json.loads(result.stdout)
    assert report["complete"] is True
    assert [row["receipt_delay_seconds"] for row in report["events"]] == [7] * len(paths) + [
        4
    ] * len(paths)


def test_incomplete_or_reordered_is_not_a_pass() -> None:
    path = ["primary"]
    receipts = _receipts("primary")
    trial = {"ticks": _ticks(path), "receipts": receipts, "withheld": path}
    complete, events = audit({**trial, "receipts": receipts[:1]})
    assert not complete
    assert events[-1]["receipt_delay_seconds"] is None
    assert not audit({**trial, "ticks": _ticks(path)[:11], "receipts": receipts[:1]})[0]
    assert not audit({**trial, "withheld": ["monitor"]})[0]
    assert not audit({**trial, "ticks": _ticks([]), "receipts": []})[0]
    receipts[0]["received"] = START + 410
    assert not audit(trial)[0]


@pytest.mark.parametrize(
    "change",
    [
        {"observed": True},
        {"received": START + 269},
        {"received": START + 421},
        {"observed": START + 271},
        {"event": "recovery"},
        {"path": "monitor"},
        {"private": "unexpected"},
    ],
)
def test_reject_unbound_receipts(change: dict[str, object]) -> None:
    receipts = _receipts("primary")
    receipts[0].update(change)
    with pytest.raises(ValueError):
        audit({"ticks": _ticks(["primary"]), "receipts": receipts, "withheld": ["primary"]})


def test_duplicate_gap_and_missing_baseline() -> None:
    ticks = _ticks(["monitor"])
    receipts = _receipts("monitor")
    trial = {"ticks": ticks, "receipts": receipts, "withheld": ["monitor"]}
    with pytest.raises(ValueError):
        audit({**trial, "receipts": receipts * 2})
    with pytest.raises(ValueError):
        audit({**trial, "ticks": ticks[:2] + ticks[3:]})
    del ticks[0]["primary"]
    with pytest.raises(ValueError):
        audit(trial)
