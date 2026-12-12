"""Read version-pinned data from the production warm S3 service."""

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Protocol, TypedDict, Unpack, cast

if TYPE_CHECKING:
    from collections.abc import Iterator

WARM_ENDPOINT = "https://thanos-warm-api:9000"
WORKSHOP_BUCKET = "thanos-workshop"
UNEXPECTED_SOURCE_ENDPOINT = "unexpected source endpoint"
OBJECT_VERSION_REQUIRED = "object version required"
SOURCE_VERSION_CHANGED = "source version changed"


class Body(Protocol):
    """Raw S3 stream seam: lazily readable chunks with an explicit close."""

    def read(self, amount: int) -> bytes:
        """Read one reviewed chunk of the object stream."""
        ...

    def close(self) -> None:
        """Release the underlying stream."""
        ...


class Meta(Protocol):
    """Client meta endpoint seam."""

    endpoint_url: str


class ObjectRequest(TypedDict):
    """Required names on the S3 conditional GET wire contract."""

    Bucket: str
    Key: str
    IfMatch: str


class Client(Protocol):
    """Pinned warm S3 client seam: a typed get_object conditional read."""

    meta: Meta

    def get_object(self, **request: Unpack[ObjectRequest]) -> "dict[str, object]":
        """Fetch the object on the exact reviewed version."""
        ...


class VersionedBody:
    """Body seam carrying the reviewed ETag header over the raw S3 stream."""

    headers: Mapping[str, str]

    def __init__(self, body: Body, etag: str) -> None:
        """Bind the raw reader and the conditional-GET ETag."""
        self.headers = {"ETag": etag}
        self.read: Callable[[int], bytes] = body.read


@contextmanager
def conditional_body(client: Client, key: str, etag: str) -> "Iterator[VersionedBody]":
    """Yield the exact versioned body only from the pinned warm endpoint."""
    if client.meta.endpoint_url.rstrip("/") != WARM_ENDPOINT:
        raise ValueError(UNEXPECTED_SOURCE_ENDPOINT)
    if not etag or etag == "*":
        raise ValueError(OBJECT_VERSION_REQUIRED)
    result = client.get_object(Bucket=WORKSHOP_BUCKET, Key=key, IfMatch=etag)
    raw = result.get("Body")
    close = getattr(raw, "close", None)
    if not callable(close):
        message = "missing source body"
        raise TypeError(message)
    try:
        if result.get("ETag") != etag:
            raise ValueError(SOURCE_VERSION_CHANGED)
        if not callable(getattr(raw, "read", None)):
            message = "unreadable source body"
            raise TypeError(message)
        yield VersionedBody(cast("Body", raw), etag)
    finally:
        close()
