"""Match independently verified fallback receipts to one isolated heartbeat trial."""

import json
import sys
from dataclasses import asdict, dataclass
from enum import StrEnum

from scripts.heartbeat_audit import PathName, State, replay


class Event(StrEnum):
    """Only a missing-to-fresh transition is a recovery."""

    FIRING = "firing"
    RECOVERY = "recovery"


@dataclass(frozen=True)
class Expected:
    """Identify the original transition, not the most recent retry."""

    path: PathName
    event: Event
    observed: int


def expected_events(ticks: object) -> list[Expected]:
    """Require both paths fresh at baseline and uninterrupted receiver coverage."""
    changes = replay(ticks)
    start = changes[0].observed
    initial = {c.path for c in changes if c.observed == start and c.state == State.FRESH}
    if initial != set(PathName):
        raise ValueError
    events = []
    for change in changes:
        if change.observed == start:
            continue
        if change.state == State.UNKNOWN:
            raise ValueError
        event = Event.FIRING if change.state == State.MISSING else Event.RECOVERY
        events.append(Expected(change.path, event, change.observed))
    return events


def _receipts(rows: object, through: int) -> dict[Expected, int]:
    """Require a one-to-one binding and a receipt inside the reviewed timeline."""
    if not isinstance(rows, list):
        raise TypeError
    received: dict[Expected, int] = {}
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {"path", "event", "observed", "received"}:
            raise ValueError
        observed, at = row["observed"], row["received"]
        if type(observed) is not int or type(at) is not int or not observed <= at <= through:
            raise ValueError
        key = Expected(PathName(row["path"]), Event(row["event"]), observed)
        if key in received:
            raise ValueError
        received[key] = at
    return received


def audit(trial: object) -> tuple[bool, list[dict[str, object]]]:
    """Report transition-to-receipt latency; silence is not a successful exercise."""
    if not isinstance(trial, dict) or trial.keys() != {"ticks", "receipts", "withheld"}:
        raise ValueError
    withheld = trial["withheld"]
    if not isinstance(withheld, list) or not withheld:
        raise ValueError
    planned = {PathName(path) for path in withheld}
    if len(planned) != len(withheld):
        raise ValueError
    ticks = trial["ticks"]
    events = expected_events(ticks)
    receipts = _receipts(trial["receipts"], ticks[-1]["at"])
    if receipts.keys() - set(events):
        raise ValueError
    results = []
    open_paths: set[PathName] = set()
    complete = {event.path for event in events} == planned
    last: dict[PathName, int] = {}
    for event in events:
        if event.event == Event.FIRING:
            open_paths.add(event.path)
        else:
            open_paths.remove(event.path)
        at = receipts.get(event)
        if at is None or at < last.get(event.path, 0):
            complete = False
        if at is not None:
            last[event.path] = at
        latency = None if at is None else at - event.observed
        results.append({**asdict(event), "receipt_delay_seconds": latency})
    return complete and not open_paths, results


def main() -> int:
    """Return 0 for matched cycles, 1 for incomplete evidence and 2 for invalid input."""
    try:
        complete, rows = audit(json.load(sys.stdin))
    except (ValueError, TypeError, RecursionError):
        sys.stderr.write("Invalid fallback trial.\n")
        return 2
    print(json.dumps({"complete": complete, "events": rows}))
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
