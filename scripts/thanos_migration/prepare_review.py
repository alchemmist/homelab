"""Prepare private comparison inputs on the trusted side, outside the worker image."""

from __future__ import annotations

import hashlib
import json
from contextlib import closing
from dataclasses import asdict
from typing import TYPE_CHECKING, cast

from .check_job import render
from .check_object import Review, _listing, _unique
from .inventory import BAD_BLOCK, reconcile_block
from .readback import ENDPOINT
from .source import WARM_ENDPOINT, WORKSHOP_BUCKET
from .stage import PAUSED

if TYPE_CHECKING:
    from collections.abc import Callable

    from .check_object import Reader
    from .source import Body
    from .transfer import Version

MAX_METADATA = 512 * 1024


def _metadata(
    source: Reader, meta: str, size: int, tag: str, gate: Callable[[], None]
) -> dict[str, object]:
    gate()
    response = source.get_object(Bucket=WORKSHOP_BUCKET, Key=meta, IfMatch=tag)
    with closing(cast("Body", response["Body"])) as stream:
        gate()
        if (
            response["ETag"] != tag
            or type(response["ContentLength"]) is not int
            or response["ContentLength"] != size
        ):
            raise ValueError(BAD_BLOCK)
        raw = stream.read(size + 1)
        gate()
        if len(raw) != size or stream.read(1) != b"":
            raise ValueError(BAD_BLOCK)
    metadata = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(metadata, dict):
        raise TypeError(BAD_BLOCK)
    return metadata


def prepare(
    review: Review, source: Reader, candidate: Reader, healthy: Callable[[], bool]
) -> bytes:
    """Independently verify proposed versions and replace untrusted metadata before review."""

    def gate() -> None:
        if healthy() is not True:
            raise RuntimeError(PAUSED)

    def snapshot(reader: Reader) -> dict[str, Version]:
        gate()
        listing = _listing(reader, f"{uid}/")
        gate()
        if _listing(reader, f"markers/{uid}-"):
            raise ValueError(BAD_BLOCK)
        return listing

    uid = review.key.partition("/")[0]
    meta = f"{uid}/meta.json"
    if source.meta.endpoint_url != WARM_ENDPOINT or candidate.meta.endpoint_url != ENDPOINT:
        raise ValueError(BAD_BLOCK)
    src, dst = snapshot(source), snapshot(candidate)
    size, tag = src[meta]
    if (
        size > MAX_METADATA
        or tag != review.metadata_tag
        or src[review.key] != (review.size, review.source_tag)
        or dst[review.key] != (review.size, review.candidate_tag)
    ):
        raise ValueError(BAD_BLOCK)
    metadata = _metadata(source, meta, size, tag, gate)
    plan = reconcile_block(
        uid, metadata, {k: v[0] for k, v in src.items()}, {k: v[0] for k, v in dst.items()}
    )
    if review.key not in plan.present or snapshot(source) != src or snapshot(candidate) != dst:
        raise ValueError(BAD_BLOCK)
    result = Review(
        review.run_id,
        review.key,
        review.size,
        review.source_tag,
        review.candidate_tag,
        tag,
        metadata,
    )
    payload = json.dumps(
        asdict(result), sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    if len(payload) > MAX_METADATA:
        raise ValueError(BAD_BLOCK)
    render(review.run_id, hashlib.sha256(payload).hexdigest())
    gate()
    return payload
