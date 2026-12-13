"""Exercise receiver-side loss, delayed delivery and recovery without a live webhook."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.heartbeat_audit import PathName, State, Transition, replay

RECEIVER = Path(__file__).resolve().parents[2] / "scripts/heartbeat_audit.py"
START = 1797120000


def _ticks() -> list[dict[str, int]]:
    """Use a fixed UTC clock independent of Prometheus, Thanos and Grafana."""
    return [{"at": START + second} for second in range(0, 361, 30)]


@pytest.mark.parametrize("lost", [("primary",), ("monitor",), ("monitor", "primary"), ()])
def test_isolated_receiver(lost: tuple[str, ...]) -> None:
    """Only simulated receipts reach the child process; it never contacts a provider."""
    ticks = _ticks()
    for tick in ticks[::2]:
        for path in PathName:
            if path not in lost or tick in (ticks[0], ticks[-1]):
                tick[path] = tick["at"]
    result = subprocess.run(
        [sys.executable, "-I", str(RECEIVER)],
        input=json.dumps(ticks),
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    observed = json.loads(result.stdout)
    assert observed["through"] == START + 360
    assert observed["transitions"] == [
        *[{"observed": START, "path": path, "state": "unknown", "age": 0} for path in PathName],
        *[{"observed": START, "path": path, "state": "fresh", "age": 0} for path in PathName],
        *[{"observed": START + 270, "path": path, "state": "missing", "age": 270} for path in lost],
        *[{"observed": START + 360, "path": path, "state": "fresh", "age": 0} for path in lost],
    ]


def test_replayed_and_late_receipts_cannot_clear_a_loss() -> None:
    ticks = _ticks()
    for tick in ticks:
        tick["monitor"] = START
    ticks[-2]["monitor"] = START + 60
    ticks[-1]["monitor"] = START + 300
    assert replay(ticks)[-3:] == [
        Transition(START + 270, PathName.MONITOR, State.MISSING, 270),
        Transition(START + 270, PathName.PRIMARY, State.MISSING, 270),
        Transition(START + 360, PathName.MONITOR, State.FRESH, 60),
    ]


def test_receiver_gap_invalidates_both_paths() -> None:
    ticks = _ticks()
    ticks[0].update(monitor=START, primary=START)
    ticks[-1]["primary"] = START + 330
    assert replay([ticks[0], ticks[-1]])[-2:] == [
        Transition(START + 360, path, State.UNKNOWN, 0) for path in PathName
    ]


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{}],
        [{"at": False}],
        [{"at": 0, "primary": 1}],
        [{"at": 1}, {"at": 1}],
        [{"at": 1}, {"at": 0}],
        [{"at": 1, "monitor": -1}],
        [{"at": 1, "extra": "private"}],
    ],
)
def test_reject_invalid_timeline(rows: object) -> None:
    with pytest.raises(ValueError):
        replay(rows)
