"""Read back one pinned S5 data object against a trusted staging result."""

from __future__ import annotations

import hashlib
import re
import time
from typing import TYPE_CHECKING, cast

from .receipt import persist_evidence
from .source import WARM_ENDPOINT, WORKSHOP_BUCKET
from .stage import CHUNK_BYTES, DEFAULT_RATE_BYTES, KEY_PATTERN, PAUSED

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from .source import Body, Client

ENDPOINT = "https://thanos-warm-s5-api:9000"
ETAG = r'"[a-zA-Z0-9-]+"'


def _digest(body: Body, size: int, gate: Callable[[], None]) -> str:
    """Bound the stream and rate per serial verifier, including a final EOF probe."""
    digest = hashlib.sha256()
    remaining = size
    while True:
        gate()
        chunk: object = body.read(min(CHUNK_BYTES, remaining + 1))
        if not isinstance(chunk, bytes) or len(chunk) > remaining:
            message = "invalid source or destination stream"
            raise ValueError(message)
        if not chunk:
            break
        remaining -= len(chunk)
        digest.update(chunk)
        time.sleep(len(chunk) / DEFAULT_RATE_BYTES)
    if remaining:
        message = "short source or destination stream"
        raise ValueError(message)
    return digest.hexdigest()


def _read(result: dict[str, object], size: int, version: str, gate: Callable[[], None]) -> str:
    """Close even a stale response before allowing the caller to publish evidence."""
    body = result.get("Body")
    close = getattr(body, "close", None)
    if not callable(close):
        message = "missing source or destination body"
        raise TypeError(message)
    try:
        length = result.get("ContentLength")
        if result.get("ETag") != version or type(length) is not int or length != size:
            message = "source or destination metadata mismatch"
            raise ValueError(message)
        return _digest(cast("Body", body), size, gate)
    finally:
        close()


def verify(
    client: Client,
    staged: tuple[str, int, str, str],
    version: str,
    healthy: Callable[[], bool],
    root: Path,
    *,
    before_receipt: Callable[[], None] | None = None,
) -> None:
    """Record both versions only after a complete read and a final health check."""
    key, size, source, expected = staged
    if client.meta.endpoint_url.rstrip("/") != ENDPOINT:
        message = "unexpected destination endpoint"
        raise ValueError(message)
    if not re.fullmatch(KEY_PATTERN, key) or type(size) is not int or size < 1:
        message = "invalid data object"
        raise ValueError(message)
    if not all(re.fullmatch(ETAG, tag) for tag in (source, version)) or not re.fullmatch(
        r"[a-f0-9]{64}", expected
    ):
        message = "invalid version or digest"
        raise ValueError(message)

    def gate() -> None:
        if healthy() is not True:
            raise RuntimeError(PAUSED)

    gate()
    result = client.get_object(Bucket=WORKSHOP_BUCKET, Key=key, IfMatch=version)
    if _read(result, size, version, gate) != expected:
        message = "destination digest mismatch"
        raise ValueError(message)
    if before_receipt is not None:
        gate()
        before_receipt()
    directory = root / "destination-evidence"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        message = "unsafe evidence directory"
        raise ValueError(message)
    gate()
    persist_evidence(directory, (key, size, source, version, expected))


def compare_existing(
    source: Client,
    destination: Client,
    approved: tuple[str, int, str, str],
    healthy: Callable[[], bool],
    refresh: Callable[[str], tuple[tuple[int, str], tuple[int, str] | None]],
    root: Path,
) -> str:
    """Stream a reviewed existing pair without staging payloads or issuing any writes to S3."""
    key, size, source_tag, destination_tag = approved
    if (
        source.meta.endpoint_url.rstrip("/") != WARM_ENDPOINT
        or destination.meta.endpoint_url.rstrip("/") != ENDPOINT
    ):
        message = "unexpected comparison endpoint"
        raise ValueError(message)
    if (
        not re.fullmatch(KEY_PATTERN, key)
        or type(size) is not int
        or size < 1
        or not all(re.fullmatch(ETAG, tag) for tag in (source_tag, destination_tag))
    ):
        message = "invalid comparison scope"
        raise ValueError(message)

    def gate() -> None:
        if healthy() is not True:
            raise RuntimeError(PAUSED)

    def confirm() -> None:
        gate()
        original, candidate = refresh(key)
        if (
            candidate is None
            or type(original[0]) is not int
            or type(candidate[0]) is not int
            or original != (size, source_tag)
            or candidate != (size, destination_tag)
        ):
            message = "comparison inventory changed"
            raise ValueError(message)
        gate()

    confirm()
    result = source.get_object(Bucket=WORKSHOP_BUCKET, Key=key, IfMatch=source_tag)
    digest = _read(result, size, source_tag, gate)
    confirm()
    verify(
        destination,
        (key, size, source_tag, digest),
        destination_tag,
        healthy,
        root,
        before_receipt=confirm,
    )
    return digest
