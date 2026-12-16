"""Bind a single missing-object transfer to a reviewed, stable block inventory."""

from __future__ import annotations

import re
from functools import partial
from threading import Lock
from typing import TYPE_CHECKING

from .check_object import _listing
from .inventory import BAD_BLOCK, reconcile_block
from .prepare_review import MAX_METADATA, _metadata
from .readback import ENDPOINT, ETAG
from .source import WARM_ENDPOINT
from .stage import KEY_PATTERN, PAUSED

if TYPE_CHECKING:
    from collections.abc import Callable

    from .check_object import Reader
    from .transfer import Version


def _snapshot(uid: str, gate: Callable[[], None], reader: Reader) -> dict[str, Version]:
    gate()
    entries = _listing(reader, f"{uid}/")
    gate()
    if _listing(reader, f"markers/{uid}-"):
        raise ValueError(BAD_BLOCK)
    gate()
    return entries


def _validate(
    key: str,
    version: Version,
    metadata_tag: str,
    source: Reader,
    src: dict[str, Version],
    dst: dict[str, Version],
    gate: Callable[[], None],
) -> None:
    uid = key.partition("/")[0]
    meta = f"{uid}/meta.json"
    size, tag = src.get(meta, (0, ""))
    if size > MAX_METADATA or tag != metadata_tag or src.get(key) != version or key in dst:
        raise ValueError(BAD_BLOCK)
    manifest = _metadata(source, meta, size, tag, gate)
    plan = reconcile_block(
        uid, manifest, {k: v[0] for k, v in src.items()}, {k: v[0] for k, v in dst.items()}
    )
    if key not in plan.missing:
        raise ValueError(BAD_BLOCK)


def missing_object_refresh(
    key: str,
    version: Version,
    metadata_tag: str,
    source: Reader,
    candidate: Reader,
    healthy: Callable[[], bool],
) -> Callable[[str], tuple[Version, Version | None]]:
    """Build independent issuer or worker observations before staging; never grant a write."""
    if (
        not re.fullmatch(KEY_PATTERN, key)
        or type(version[0]) is not int
        or version[0] <= 0
        or not re.fullmatch(ETAG, version[1])
        or not re.fullmatch(ETAG, metadata_tag)
        or source.meta.endpoint_url != WARM_ENDPOINT
        or candidate.meta.endpoint_url != ENDPOINT
    ):
        raise ValueError(BAD_BLOCK)
    uid = key.partition("/")[0]

    def gate() -> None:
        if healthy() is not True:
            raise RuntimeError(PAUSED)

    snapshot = partial(_snapshot, uid, gate)
    lock = Lock()
    src, dst = snapshot(source), snapshot(candidate)
    _validate(key, version, metadata_tag, source, src, dst, gate)
    observed: Version | None = None

    stopped = False

    def refresh(requested: str) -> tuple[Version, Version | None]:
        nonlocal observed, stopped
        with lock:
            if stopped:
                raise ValueError(BAD_BLOCK)
            stopped = True
            if requested != key or snapshot(source) != src:
                raise ValueError(BAD_BLOCK)
            current = snapshot(candidate)
            target = current.pop(key, None)
            if (
                current != dst
                or (target is not None and target[0] != version[0])
                or (observed is not None and observed != target)
            ):
                raise ValueError(BAD_BLOCK)
            observed = target
            stopped = False
            return version, target

    if refresh(key)[1] is not None:
        raise ValueError(BAD_BLOCK)
    return refresh
