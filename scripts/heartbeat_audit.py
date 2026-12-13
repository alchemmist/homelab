"""Replay sanitized heartbeat observations on an isolated receiver clock, without network I/O."""

import json
import sys
from dataclasses import asdict, dataclass
from enum import StrEnum

MAX_TICK = 30
MAX_DELAY = 60
DEADLINE = 270


class PathName(StrEnum):
    """Independent evidence streams, not inferred causes."""

    MONITOR = "monitor"
    PRIMARY = "primary"


class State(StrEnum):
    """A receiver blind spot must never be treated as evidence of sender failure."""

    UNKNOWN = "unknown"
    FRESH = "fresh"
    MISSING = "missing"


@dataclass(frozen=True)
class Transition:
    """Only timing and path metadata may leave the receiver."""

    observed: int
    path: PathName
    state: State
    age: int


@dataclass
class Signal:
    """Track the latest source timestamp rather than extending life on redelivery."""

    path: PathName
    since: int
    latest: int | None = None
    state: State = State.UNKNOWN

    def observe(self, now: int, sent: int | None) -> Transition | None:
        """Require fresh evidence after a gap; reject old, delayed and duplicate receipts."""
        if (
            sent is not None
            and sent >= self.since
            and now - sent <= MAX_DELAY
            and (self.latest is None or sent > self.latest)
        ):
            self.latest = sent
        age = now - (self.since if self.latest is None else self.latest)
        status = State.UNKNOWN if self.latest is None else State.FRESH
        if age >= DEADLINE:
            status = State.MISSING
        if self.state == status:
            return None
        self.state = status
        return Transition(now, self.path, status, age)


def _timestamp(value: object) -> int:
    """Accept only nonnegative integer UTC seconds, never floats or booleans."""
    if type(value) is not int or value < 0:
        raise ValueError
    return value


def replay(rows: object) -> list[Transition]:
    """Process a complete ordered tick export; never synthesize ticks across receiver downtime."""
    if not isinstance(rows, list) or not rows:
        raise ValueError
    previous: int | None = None
    signals: list[Signal] = []
    changes: list[Transition] = []
    for row in rows:
        if not isinstance(row, dict) or row.keys() - {"at", *PathName}:
            raise ValueError
        now = _timestamp(row.get("at"))
        if previous is not None and now <= previous:
            raise ValueError
        if previous is None or now - previous > MAX_TICK:
            signals = [Signal(path, now) for path in PathName]
            changes.extend(Transition(now, path, State.UNKNOWN, 0) for path in PathName)
        for signal in signals:
            sent = _timestamp(row[signal.path]) if signal.path in row else None
            if sent is not None and sent > now:
                raise ValueError
            change = signal.observe(now, sent)
            if change is not None:
                changes.append(change)
        previous = now
    return changes


def main() -> int:
    """Print transitions only, never input values from rejected documents."""
    try:
        rows = json.load(sys.stdin)
        changes = replay(rows)
    except (ValueError, RecursionError):
        sys.stderr.write("Invalid receiver timeline.\n")
        return 2
    report = {"through": rows[-1]["at"], "transitions": [asdict(change) for change in changes]}
    json.dump(report, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
