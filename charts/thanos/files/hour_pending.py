"""Read-only estimate of hourly data awaiting confirmed release from warm storage."""

import json
import time
from pathlib import Path
from typing import Protocol

from hour_copy import HOUR, ULID, Bucket

MILLISECONDS_PER_SECOND = 1000
RETENTION_UPPER_BOUND_DAYS = 730
ULID_STAMP_LENGTH = 10
ULID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ULID_BASE = 32
TEXTFILE_DIRECTORY = Path("/textfile")
PENDING_METRICS_PATH = TEXTFILE_DIRECTORY / "socrat-warm-hour.prom"
PENDING_METRICS_STAGING_PATH = TEXTFILE_DIRECTORY / ".warm-hour-pending.tmp"
OBJECT_STORE_CONFIGURATION_PATH = Path("/s3/objstore.yml")
IDENTITY_MISMATCH = "hourly block identity mismatch"


class BlockInventory(Protocol):
    """The two listing and read calls this estimator needs from an object store."""

    def listing(self, prefix: str = "") -> dict[str, int]:
        """Return every key below the prefix with its size, or prefixes with zero sizes."""
        ...

    def read(self, key: str = "", *, absent: bool = False) -> bytes | None:
        """Return object bytes, or None for a missing key when absent is requested."""
        ...


def block_stamp(uid: str) -> int:
    """Decode the ULID creation time in milliseconds without importing a ULID library."""
    stamp = 0
    for char in uid[:ULID_STAMP_LENGTH]:
        stamp = stamp * ULID_BASE + ULID_ALPHABET.index(char)
    return stamp


def sample(bucket: BlockInventory, now: float) -> tuple[int, int]:
    """Measure eligible warm bytes; copied but not yet released blocks count conservatively.

    Age uses ULID creation time, not the (possibly much older)
    observation window.
    """
    inventory = bucket.listing()
    total = oldest = 0
    for key in inventory:
        uid, _, name = key.partition("/")
        if (
            name != "meta.json"
            or not ULID.fullmatch(uid)
            or uid + "/deletion-mark.json" in inventory
        ):
            continue
        raw = bucket.read(key, absent=True)
        if raw is None:
            continue
        meta = json.loads(raw)
        if (
            meta["thanos"]["downsample"]["resolution"] != HOUR
            or meta["maxTime"]
            < (now - RETENTION_UPPER_BOUND_DAYS * 86400) * MILLISECONDS_PER_SECOND
        ):
            continue
        if meta["ulid"] != uid:
            raise ValueError(IDENTITY_MISMATCH)
        prefix = uid + "/"
        files = bucket.listing(prefix)
        if prefix + "deletion-mark.json" in files or key not in files:
            continue
        oldest = max(oldest, int(now - block_stamp(uid) / MILLISECONDS_PER_SECOND))
        total += sum(files.values())
    return total, oldest


def pending_metrics(size: int, age: int, now: float) -> str:
    """Render the three gauge samples the textfile collector publishes."""
    return (
        f"socrat_warm_hour_pending_upper_bytes {size}\n"
        f"socrat_warm_hour_oldest_upper_seconds {age}\n"
        f"socrat_warm_hour_inventory_timestamp_seconds {int(now)}\n"
    )


if __name__ == "__main__":
    now = time.time()
    configuration = json.loads(OBJECT_STORE_CONFIGURATION_PATH.read_bytes())["config"]
    size, age = sample(Bucket(configuration), now)
    PENDING_METRICS_STAGING_PATH.write_text(pending_metrics(size, age, now))
    PENDING_METRICS_STAGING_PATH.replace(PENDING_METRICS_PATH)
