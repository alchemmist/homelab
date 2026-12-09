"""Stage a rate-limited logical warm inventory. Not a cutover or a consistent snapshot."""

import hashlib
import json
import os
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, cast

RETRY_ATTEMPTS = 6
STAGE_RATE_BYTES_PER_SECOND = 12 * 2**20
DISK_RESERVE_BYTES = 100 * 2**30


class LimitedWriter:
    """Stream wrapper enforcing a fixed warm-copy byte rate."""

    def __init__(self, stream: BinaryIO) -> None:
        """Wrap one binary stream while recording transferred bytes."""
        self.stream = stream
        self.started = time.monotonic()
        self.size = 0

    def write(self, data: bytes) -> None:
        """Write the chunk, then sleep to hold the reviewed steady rate."""
        self.stream.write(data)
        self.size += len(data)
        delay = self.started + self.size / STAGE_RATE_BYTES_PER_SECOND - time.monotonic()
        time.sleep(max(0, delay))


def retry_connection[T](call: Callable[[], T]) -> T | None:
    """Retry one remote call with exponential backoff until a final failure."""
    for attempt in range(RETRY_ATTEMPTS):
        try:
            return call()
        except (ConnectionError, TimeoutError):
            if attempt == RETRY_ATTEMPTS - 1:
                raise
            time.sleep(2**attempt)
    return None


def main() -> None:
    """Stage one rate-limited candidate copy with journal-verified digests.

    The candidate directory is created fresh: never replace a
    prior attempt.
    """
    sys.path.insert(0, "/scripts")
    from hour_copy import Bucket

    dest = Path("/candidate") / ("precopy-" + os.environ["HOSTNAME"])
    dest.mkdir(exist_ok=False)
    bucket = Bucket(json.loads(Path("/s3/objstore.yml").read_bytes())["config"])
    objects = retry_connection(bucket.listing)
    if objects is None:
        msg = "object listing failed"
        raise OSError(msg)
    fs = os.statvfs(dest)
    if fs.f_bavail * fs.f_frsize < sum(objects.values()) + DISK_RESERVE_BYTES:
        msg = "insufficient disk reserve"
        raise OSError(msg)
    copied = missing = 0
    tree = dest / "objects"
    with (dest / "verified.jsonl").open("x") as journal:
        for key, size in sorted(objects.items()):
            if any(part in {"", ".", ".."} for part in key.split("/")):
                msg = "unsafe object key"
                raise ValueError(msg)
            target = tree / key
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent) as temp:
                staged_blob = cast("BinaryIO", temp)

                def transfer(
                    k: str = key, staged: BinaryIO = staged_blob
                ) -> tuple[int, str] | None:
                    """Count a concurrent expiry, never propagating a deletion."""
                    staged.seek(0)
                    staged.truncate()
                    writer = LimitedWriter(staged)
                    return bucket.read(k, sink=writer, absent=True)

                proof = retry_connection(transfer)
                if proof is None:
                    missing += 1
                    continue
                temp.flush()
                os.fsync(temp.fileno())
                with Path(temp.name).open("rb") as verify:
                    digest = hashlib.file_digest(verify, "sha256").hexdigest()
                if proof != (size, digest):
                    raise ValueError("object changed or failed readback: " + key)
                os.link(temp.name, target)
            journal.write(json.dumps([key, *proof]) + chr(10))
            journal.flush()
            copied += size
        os.fsync(journal.fileno())
    print("verified bytes", copied, "disappeared since listing", missing, flush=True)


if __name__ == "__main__":
    main()
