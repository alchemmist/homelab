# Typed stub of the pinned driver's client-construction module; the package comment
# explains why these stubs exist. The gallery builds one S3-compatible client and uses the
# five operations below on it, so this declares those five and nothing else. Each response
# the caller reads by name is its own TypedDict, because the driver documents a different
# key set per verb and the gallery reads those keys directly.

from typing import Mapping, TypedDict

from botocore import Config as Config
from botocore import StreamingBody as StreamingBody


class GetObjectResponse(TypedDict):
    """One object read: the readable body plus the length the bucket advertises."""

    Body: StreamingBody
    ContentLength: int


class HeadObjectResponse(TypedDict):
    """One metadata read, limited to the two fields the gallery inspects."""

    ContentLength: int
    ContentType: str


class Client:
    """One S3-compatible client aimed at the path-addressed gallery bucket."""

    def __init__(self) -> None:
        """Build the client through the package client() factory, never directly."""
        ...

    def get_object(self, *, Bucket: str, Key: str) -> GetObjectResponse:
        """Open one object for reading."""
        ...

    def head_object(self, *, Bucket: str, Key: str) -> HeadObjectResponse:
        """Read one object metadata without its body."""
        ...

    def put_object(
        self, *, Bucket: str, Key: str, Body: bytes, ContentType: str
    ) -> None:
        """Upload one object body."""
        ...

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        """Remove one object."""
        ...

    def generate_presigned_url(
        self,
        ClientMethod: str,
        Params: Mapping[str, object] | None = ...,
        ExpiresIn: int = 3600,
    ) -> str:
        """Sign one verb for direct use by an external worker."""
        ...
