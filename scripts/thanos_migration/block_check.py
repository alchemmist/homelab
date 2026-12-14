"""Compare a complete unpublished block against independently approved data digests."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .check_object import _listing
from .inventory import BAD_BLOCK, BLOCK_ID, reconcile_block
from .prepare_review import MAX_METADATA, _metadata
from .readback import ENDPOINT, ETAG, _read
from .source import WARM_ENDPOINT, WORKSHOP_BUCKET
from .stage import KEY_PATTERN, PAUSED

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from .check_object import Reader
    from .transfer import Version


@dataclass(frozen=True)
class DataVersion:
    """One trusted size, version pair and independent SHA-256, never a write grant."""

    size: int
    source: str
    candidate: str
    sha256: str

    def __post_init__(self) -> None:
        """Reject malformed approvals before opening a stream."""
        if (
            type(self.size) is not int
            or self.size < 1
            or not re.fullmatch(ETAG, self.source)
            or not re.fullmatch(ETAG, self.candidate)
            or not re.fullmatch(r"[0-9a-f]{64}", self.sha256)
        ):
            raise ValueError(BAD_BLOCK)


def _compare(
    reader: Reader, key: str, size: int, version: str, expected: str, gate: Callable[[], None]
) -> None:
    gate()
    response = reader.get_object(Bucket=WORKSHOP_BUCKET, Key=key, IfMatch=version)
    if _read(response, size, version, gate) != expected:
        raise ValueError(BAD_BLOCK)


def compare_block(
    uid: str,
    metadata_tag: str,
    approved: Mapping[str, DataVersion],
    source: Reader,
    candidate: Reader,
    healthy: Callable[[], bool],
) -> int:
    """Return data bytes once after all conditional reads and a fresh inventory check."""
    data = dict(approved)
    if (
        source.meta.endpoint_url != WARM_ENDPOINT
        or candidate.meta.endpoint_url != ENDPOINT
        or not re.fullmatch(BLOCK_ID, uid)
        or not re.fullmatch(ETAG, metadata_tag)
        or not data
        or not all(
            key.startswith(f"{uid}/")
            and re.fullmatch(KEY_PATTERN, key)
            and type(row) is DataVersion
            for key, row in data.items()
        )
    ):
        raise ValueError(BAD_BLOCK)

    def gate() -> None:
        if healthy() is not True:
            raise RuntimeError(PAUSED)

    def snapshot(reader: Reader) -> dict[str, Version]:
        gate()
        entries = _listing(reader, f"{uid}/")
        gate()
        if _listing(reader, f"markers/{uid}-"):
            raise ValueError(BAD_BLOCK)
        return entries

    meta = f"{uid}/meta.json"
    src, dst = snapshot(source), snapshot(candidate)
    size, tag = src.get(meta, (0, ""))
    if (
        tag != metadata_tag
        or size > MAX_METADATA
        or src != {meta: (size, tag), **{k: (r.size, r.source) for k, r in data.items()}}
        or dst != {k: (r.size, r.candidate) for k, r in data.items()}
    ):
        raise ValueError(BAD_BLOCK)
    manifest = _metadata(source, meta, size, tag, gate)
    plan = reconcile_block(
        uid, manifest, {k: v[0] for k, v in src.items()}, {k: v[0] for k, v in dst.items()}
    )
    if plan.missing:
        raise ValueError(BAD_BLOCK)
    for key in plan.present:
        row = data[key]
        _compare(source, key, row.size, row.source, row.sha256, gate)
        _compare(candidate, key, row.size, row.candidate, row.sha256, gate)
        if snapshot(source) != src or snapshot(candidate) != dst:
            raise ValueError(BAD_BLOCK)
    gate()
    return sum(row.size for row in data.values())
