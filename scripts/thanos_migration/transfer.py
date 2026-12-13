"""Transfer an approved data batch under the staging lock, never publishing metadata."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import stat
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Protocol, TypedDict, Unpack

from .readback import ENDPOINT, ETAG, verify
from .source import WARM_ENDPOINT, WORKSHOP_BUCKET, Client, conditional_body
from .stage import CHUNK_BYTES, KEY_PATTERN, PAUSED, stage

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from pathlib import Path
    from typing import BinaryIO

    from .stage import Response

PUT_BYTES_PER_SECOND = 2 * 1024**2

type Version = tuple[int, str]
type Row = tuple[str, int, str, str]


class Upload:
    """Expose only bounded, paced reads to the single-attempt PUT transport."""

    def __init__(self, stream: BinaryIO, gate: Callable[[], None]) -> None:
        """Bind the private staged descriptor to the independent lease."""
        self.stream = stream
        self.gate = gate

    def read(self, amount: int = -1) -> bytes:
        """Recheck health after pacing and before releasing any bytes."""
        self.gate()
        chunk = self.stream.read(CHUNK_BYTES if amount < 0 else min(amount, CHUNK_BYTES))
        if chunk:
            time.sleep(len(chunk) / PUT_BYTES_PER_SECOND)
            self.gate()
        return chunk


class Create(TypedDict):
    """Required headers and body for the scoped create-only transport."""

    Bucket: str
    Key: str
    IfNoneMatch: str
    ContentLength: int
    ChecksumSHA256: str
    Body: Upload


class Destination(Client, Protocol):
    """Use a scoped single-attempt adapter, never a production writer."""

    def put_object(self, **request: Unpack[Create]) -> dict[str, object]:
        """Return the created ETag or propagate conflicts and uncertain outcomes."""
        ...


@dataclass(frozen=True)
class Transfer:
    """Require fresh source and destination observations for every staged object."""

    root: Path
    destination: Destination
    healthy: Callable[[], bool]
    refresh: Callable[[str], tuple[Version, Version | None]]

    def _gate(self) -> None:
        if self.healthy() is not True:
            raise RuntimeError(PAUSED)

    def _observe(self, row: Row) -> Version | None:
        key, size, source, _ = row
        self._gate()
        current, candidate = self.refresh(key)
        self._gate()
        if current != (size, source):
            message = "source changed; refresh inventory"
            raise ValueError(message)
        if candidate is not None and candidate[0] != size:
            message = "destination size conflict"
            raise ValueError(message)
        return candidate

    def _confirm(self, row: Row, version: str) -> None:
        if self._observe(row) != (row[1], version):
            message = "destination changed; refresh inventory"
            raise ValueError(message)

    def _create(self, row: Row) -> str:
        key, size, _, digest = row
        path = self.root / "objects" / key
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                message = "invalid staged file"
                raise ValueError(message)
            current = hashlib.sha256()
            while chunk := stream.read(CHUNK_BYTES):
                self._gate()
                current.update(chunk)
            if current.hexdigest() != digest:
                message = "staged content changed"
                raise ValueError(message)
            stream.seek(0)
            self._gate()
            if not os.path.samestat(info, path.lstat()):
                message = "staged path replaced before PUT"
                raise ValueError(message)
            result = self.destination.put_object(
                Bucket=WORKSHOP_BUCKET,
                Key=key,
                IfNoneMatch="*",
                ContentLength=size,
                ChecksumSHA256=base64.b64encode(bytes.fromhex(digest)).decode("ascii"),
                Body=Upload(stream, self._gate),
            )
            if not os.path.samestat(info, path.lstat()):
                message = "staged path replaced during PUT; refresh inventory"
                raise ValueError(message)
        version = result.get("ETag")
        if not isinstance(version, str) or not re.fullmatch(ETAG, version):
            message = "uncertain create; refresh inventory"
            raise ValueError(message)
        return version

    def run(self, source: Client, approved: Mapping[str, Version], *, create: bool = False) -> int:
        """Verify existing data by default. Abort on any drift, conflict or uncertain write."""
        if source.meta.endpoint_url.rstrip("/") != WARM_ENDPOINT:
            message = "unexpected source endpoint"
            raise ValueError(message)
        if self.destination.meta.endpoint_url.rstrip("/") != ENDPOINT:
            message = "unexpected destination endpoint"
            raise ValueError(message)
        rows = dict(approved)
        for key, (size, tag) in rows.items():
            if (
                not re.fullmatch(KEY_PATTERN, key)
                or type(size) is not int
                or size < 1
                or not re.fullmatch(ETAG, tag)
            ):
                message = "invalid approved object"
                raise ValueError(message)

        @contextmanager
        def get(key: str, tag: str) -> Iterator[Response]:
            with conditional_body(source, key, tag) as body:
                yield body

        total = 0
        with closing(stage(self.root, rows, get, self.healthy)) as reader:
            for row in reader:
                existing = self._observe(row)
                if existing is None and create is not True:
                    message = "missing destination in verification-only mode"
                    raise FileNotFoundError(message)
                version = self._create(row) if existing is None else existing[1]
                verify(
                    self.destination,
                    row,
                    version,
                    self.healthy,
                    self.root,
                    before_receipt=partial(self._confirm, row, version),
                )
                total += row[1]
        return total
