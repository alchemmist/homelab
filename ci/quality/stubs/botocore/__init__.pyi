# Reviewed typed surface of the pinned boto3/botocore object-storage driver.
#
# The driver ships only with the authwall runtime image (services/authwall/Dockerfile
# installs the pinned boto3), so the repository venv never has the driver's real types
# for mypy to read. This stub declares only the surface the checked repository modules
# use, follows the reviewed ci/quality/stubs/psycopg precedent, and ships no runtime
# code: the driver stays a real runtime dependency installed in the image, never here.
#
# `Any` appears nowhere. A response the caller reads by name is a TypedDict; a response
# the caller only walks generically stays a Mapping of object. Buckets, keys, and bodies
# stay str/bytes.

from typing import Mapping


class StreamingBody:
    """One object body streamed out of the bucket."""

    def read(self, size: int = -1) -> bytes:
        """Read up to size bytes, or the remainder when size is negative."""
        ...

    def close(self) -> None:
        """Release the connection the body streams over."""
        ...


class ClientError(Exception):
    """One failed request, carrying the response document the driver built."""

    response: Mapping[str, Mapping[str, object]]


class Config:
    """Per-client signing and addressing options."""

    def __init__(
        self,
        *,
        signature_version: str = ...,
        s3: Mapping[str, object] = ...,
    ) -> None:
        """Record the two options the gallery client sets."""
        ...
