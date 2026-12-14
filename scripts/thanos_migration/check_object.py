"""Check one existing S5 object with read-only mounts and independent run health."""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import re
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast
from urllib.parse import parse_qs, urlsplit

from .health import HealthLease
from .inventory import BAD_BLOCK, reconcile_block
from .readback import ENDPOINT, ETAG, compare_existing
from .source import WARM_ENDPOINT, WORKSHOP_BUCKET, Client
from .stage import KEY_PATTERN, PAUSED

if TYPE_CHECKING:
    from collections.abc import Callable

    from .transfer import Version


class Reader(Client, Protocol):
    """Only list, pinned read and close are needed on either store."""

    def list_objects_v2(self, **params: str) -> dict[str, object]:
        """List one bounded block or marker prefix."""
        ...

    def close(self) -> None:
        """Close pooled connections."""
        ...


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError(BAD_BLOCK)
    return result


def _listing(reader: Reader, prefix: str) -> dict[str, Version]:
    page = reader.list_objects_v2(Bucket=WORKSHOP_BUCKET, Prefix=prefix)
    rows = page.get("Contents", [])
    if (
        page.get("IsTruncated") is not False
        or page.get("Name") != WORKSHOP_BUCKET
        or page.get("Prefix") != prefix
        or not isinstance(rows, list)
        or type(page.get("KeyCount")) is not int
        or page["KeyCount"] != len(rows)
        or page.get("CommonPrefixes")
        or page.get("NextContinuationToken")
    ):
        raise ValueError(BAD_BLOCK)
    objects: dict[str, Version] = {}
    for row in rows:
        key, size, tag = row["Key"], row["Size"], row["ETag"]
        if (
            not isinstance(key, str)
            or not key.startswith(prefix)
            or key in objects
            or type(size) is not int
            or size < 1
            or not re.fullmatch(ETAG, tag)
        ):
            raise ValueError(BAD_BLOCK)
        objects[key] = (size, tag)
    return objects


@dataclass(frozen=True)
class Review:
    """One trusted, run-specific comparison input, without any write permission."""

    run_id: str
    key: str
    size: int
    source_tag: str
    candidate_tag: str
    metadata_tag: str
    metadata: dict[str, object]

    def __post_init__(self) -> None:
        """Reject non-data keys, wildcards and invalid sizes before storage access."""
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", self.run_id)
            or not re.fullmatch(KEY_PATTERN, self.key)
            or type(self.size) is not int
            or self.size <= 0
            or not all(
                re.fullmatch(ETAG, tag)
                for tag in (self.source_tag, self.candidate_tag, self.metadata_tag)
            )
        ):
            raise ValueError(BAD_BLOCK)

    def verify(
        self, source: Reader, candidate: Reader, healthy: Callable[[], bool], root: Path
    ) -> int:
        """Require the reviewed metadata version and fresh marker checks on every refresh."""
        uid = self.key.partition("/")[0]

        def inventory(reader: Reader) -> dict[str, Version]:
            if healthy() is not True:
                raise RuntimeError(PAUSED)
            entries = _listing(reader, f"{uid}/")
            if healthy() is not True:
                raise RuntimeError(PAUSED)
            if _listing(reader, f"markers/{uid}-"):
                raise ValueError(BAD_BLOCK)
            return entries

        def refresh(key: str) -> tuple[Version, Version]:
            src, dst = inventory(source), inventory(candidate)
            if src[f"{uid}/meta.json"][1] != self.metadata_tag:
                raise ValueError(BAD_BLOCK)
            plan = reconcile_block(
                uid,
                self.metadata,
                {k: v[0] for k, v in src.items()},
                {k: v[0] for k, v in dst.items()},
            )
            if key not in plan.present:
                raise ValueError(BAD_BLOCK)
            return src[key], dst[key]

        compare_existing(
            source,
            candidate,
            (self.key, self.size, self.source_tag, self.candidate_tag),
            healthy,
            refresh,
            root,
        )
        return self.size


def _reader(directory: Path, endpoint: str, review: Review) -> Reader:
    settings = json.loads((directory / "objstore.yml").read_bytes(), object_pairs_hook=_unique)[
        "config"
    ]
    if (
        settings["endpoint"] != endpoint.removeprefix("https://")
        or settings["bucket"] != WORKSHOP_BUCKET
        or settings.get("insecure", False) is not False
        or not all(
            isinstance(settings[k], str) and settings[k].strip()
            for k in ("access_key", "secret_key")
        )
    ):
        raise ValueError(BAD_BLOCK)
    config = importlib.import_module("botocore.config").Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        retries={"total_max_attempts": 1},
        proxies={},
        connect_timeout=4,
        read_timeout=5,
    )
    client = importlib.import_module("boto3").client(
        "s3",
        region_name="us-east-1",
        endpoint_url=endpoint,
        verify="/trust/ca.crt",
        config=config,
        aws_access_key_id=settings["access_key"],
        aws_secret_access_key=settings["secret_key"],
    )

    uid = review.key.partition("/")[0]
    prefixes = (f"{uid}/", f"markers/{uid}-")
    sequence = iter(
        (*prefixes, None, *prefixes, *prefixes)
        if endpoint == WARM_ENDPOINT
        else (*prefixes, *prefixes, None, *prefixes)
    )
    bucket = f"{endpoint}/{WORKSHOP_BUCKET}"

    def restrict(request: object, **_kwargs: object) -> None:
        url = getattr(request, "url", "")
        expected = next(sequence, "")
        if getattr(request, "method", None) != "GET" or expected == "":
            raise ValueError(BAD_BLOCK)
        if expected is None:
            if url != f"{bucket}/{review.key}":
                raise ValueError(BAD_BLOCK)
            return
        params = parse_qs(urlsplit(url).query, keep_blank_values=True, strict_parsing=True)
        if (
            not url.startswith(f"{bucket}?")
            or params.get("prefix") != [expected]
            or params.get("list-type") != ["2"]
        ):
            raise ValueError(BAD_BLOCK)

    client.meta.events.register("before-send.s3", restrict)
    return cast("Reader", client)


def run() -> int:
    """Verify the mounted review under its independently renewed lease."""
    if os.environ.get("SSLKEYLOGFILE") or len(sys.argv) != 1:
        raise ValueError(BAD_BLOCK)
    raw = Path("/review/object.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != os.environ.get("CHECK_REVIEW_SHA256"):
        raise ValueError(BAD_BLOCK)
    review = Review(**json.loads(raw, object_pairs_hook=_unique))
    if review.run_id != os.environ.get("CHECK_RUN_ID"):
        raise ValueError(BAD_BLOCK)
    healthy = HealthLease("/observer/health.json", review.run_id)
    if not healthy():
        raise RuntimeError(PAUSED)
    with (
        closing(_reader(Path("/source"), WARM_ENDPOINT, review)) as source,
        closing(_reader(Path("/candidate"), ENDPOINT, review)) as candidate,
    ):
        return review.verify(source, candidate, healthy, Path("/evidence"))


def main() -> int:
    """Read fixed private mounts and emit only a verified byte count or generic denial."""
    logging.disable(logging.CRITICAL)
    sys.excepthook = lambda *_args: print("comparison stopped", file=sys.stderr)
    try:
        total = run()
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError):
        print("comparison stopped", file=sys.stderr)
        return 1
    print(json.dumps({"verified_bytes": total}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
