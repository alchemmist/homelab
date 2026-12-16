"""Compare two private PostgreSQL snapshots without inferring archived bytes."""

import json
import re
import sys
from dataclasses import dataclass

MICROS = 1_000_000


@dataclass(frozen=True)
class Sample:
    """One primary observation; identifiers never appear in the report."""

    sample_us: int
    system_id: int
    postmaster_us: int
    reset_us: int
    timeline: str
    record_bytes: int
    insert_bytes: int

    def __post_init__(self) -> None:
        """Reject partial, malformed and chronologically impossible observations."""
        stamps = self.sample_us, self.system_id, self.postmaster_us, self.reset_us
        if not all(type(v) is int and v > 0 for v in stamps):
            raise ValueError
        if not all(type(v) is int and v >= 0 for v in (self.record_bytes, self.insert_bytes)):
            raise ValueError
        if max(self.postmaster_us, self.reset_us) > self.sample_us:
            raise ValueError
        if not re.fullmatch(r"[0-9A-F]{8}", self.timeline) or not int(self.timeline, 16):
            raise ValueError

    def epoch(self) -> tuple[int, int, int, str]:
        """Bind comparison to one system, server lifetime, statistics reset and timeline."""
        return self.system_id, self.postmaster_us, self.reset_us, self.timeline


def measure(first: Sample, last: Sample) -> dict[str, int | float]:
    """Separate WAL record volume from insert position advancement."""
    elapsed = last.sample_us - first.sample_us
    records = last.record_bytes - first.record_bytes
    advance = last.insert_bytes - first.insert_bytes
    if first.epoch() != last.epoch() or elapsed <= 0 or min(records, advance) < 0:
        raise ValueError
    return {
        "elapsed_us": elapsed,
        "record_bytes": records,
        "insert_advance_bytes": advance,
        "record_bytes_per_second": records * MICROS / elapsed,
        "insert_advance_bytes_per_second": advance * MICROS / elapsed,
    }


def main() -> int:
    """Read exactly two JSON lines and print only aggregate measurements."""
    try:
        first, last = (Sample(**json.loads(line)) for line in sys.stdin)
        result = measure(first, last)
    except (ValueError, TypeError, OverflowError):
        print("Expected two comparable primary samples", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
