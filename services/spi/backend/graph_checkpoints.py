"""Private RustFS checkpoints, outside the evidence reader's prefix."""

import datetime
import hashlib
import json
import re
import time
from http import HTTPStatus
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from services.spi.backend.graph_contract import (
        MAX_GRAPHS,
        canonical,
        validate_graph,
        validate_png,
    )
    from services.spi.backend.s3_evidence import MAX_BYTES, ImmutableStore, StoragePermanent
else:
    from graph_contract import MAX_GRAPHS, canonical, validate_graph, validate_png
    from s3_evidence import MAX_BYTES, ImmutableStore, StoragePermanent

_HEX = re.compile(r"[0-9a-f]{64}")
_CAPTURE_LIMIT = 65536
_HEADER_LIMIT = 128
_DIGEST_BYTES = 32


def _key(event: object, render: object) -> str:
    """Derive a single object name from the existing reference, never a caller path."""
    for value in (event,) if render is None else (event, render):
        if not isinstance(value, str) or not _HEX.fullmatch(value):
            raise StoragePermanent
    leaf = "capture" if render is None else render
    return f"spi-checkpoints/v1/{event}/{leaf}"


def _timestamp(value: object) -> str:
    """Preserve the exact UTC string, including fractional seconds."""
    if not isinstance(value, str) or not value.endswith("+00:00"):
        raise StoragePermanent
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError:
        raise StoragePermanent from None
    if parsed.isoformat() != value:
        raise StoragePermanent
    return value


def validate_checkpoint(data: bytes, collected: str | None) -> None:
    """Check the legacy capture or PNG format before upload and after download."""
    if collected is not None:
        _timestamp(collected)
        validate_png(data)
        return
    if len(data) > _CAPTURE_LIMIT:
        raise StoragePermanent
    try:
        state = json.loads(data)
        if not isinstance(state, dict) or set(state) != {"observed_at", "specs"}:
            raise StoragePermanent
        _timestamp(state["observed_at"])
        specs = state["specs"]
        if not isinstance(specs, list) or not 1 <= len(specs) <= MAX_GRAPHS:
            raise StoragePermanent
        normalized = [validate_graph(spec) for spec in specs]
        if len({spec["id"] for spec in normalized}) != len(specs):
            raise StoragePermanent
        if normalized != specs or canonical(state).encode("ascii") != data:
            raise StoragePermanent
    except (ValueError, RecursionError):
        raise StoragePermanent from None


class GraphCheckpoints(ImmutableStore):
    """Store bytes and collection time atomically with a key-bound SHA-256 checksum."""

    _limit = MAX_BYTES + _HEADER_LIMIT

    def save(self, event: str, render: str | None, data: bytes, collected: str | None) -> None:
        """Verify existing bytes on retry, including the original collection timestamp."""
        key = _key(event, render)
        if (render is None) != (collected is None) or type(data) is not bytes:
            raise StoragePermanent
        validate_checkpoint(data, collected)
        payload = (collected or "").encode("ascii") + b"\n" + data
        digest = hashlib.sha256(key.encode("ascii") + payload).digest()
        self._ensure(key, digest + payload, time.monotonic() + self._seconds)

    def load(self, event: str, render: str | None) -> tuple[bytes, str | None] | None:
        """Only a real missing object permits fresh capture."""
        key = _key(event, render)
        status, body = self._request("GET", key, b"", time.monotonic() + self._seconds)
        if status == HTTPStatus.NOT_FOUND:
            return None
        payload = body[_DIGEST_BYTES:]
        if (
            status != HTTPStatus.OK
            or hashlib.sha256(key.encode("ascii") + payload).digest() != body[:_DIGEST_BYTES]
        ):
            raise StoragePermanent
        header, separator, data = payload.partition(b"\n")
        if not separator or not header.isascii() or bool(header) != (render is not None):
            raise StoragePermanent
        collected = header.decode("ascii") or None
        validate_checkpoint(data, collected)
        return data, collected
