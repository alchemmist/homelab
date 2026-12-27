"""Send single-attempt, scoped S5 requests without exposing grants to redirects."""

from __future__ import annotations

import base64
import hashlib
import http.client
import re
import ssl
import weakref
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Unpack
from urllib.parse import parse_qs, urlsplit

from .readback import ENDPOINT, ETAG
from .source import WORKSHOP_BUCKET
from .stage import KEY_PATTERN, PAUSED

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from .source import Meta, ObjectRequest
    from .transfer import Create

HOST = urlsplit(ENDPOINT).netloc
MAX_TTL = 900
FIELDS = {
    "X-Amz-Algorithm",
    "X-Amz-Credential",
    "X-Amz-Date",
    "X-Amz-Expires",
    "X-Amz-Signature",
    "X-Amz-SignedHeaders",
}
BAD_GRANT = "invalid destination grant"


def validated_target(
    url: str, path: str, headers: dict[str, str], *, ttl_limit: int = MAX_TTL
) -> str:
    """Keep the signature byte-exact and reject ambiguous or unbound requests."""
    if not url.isascii() or not url.isprintable() or " " in url:
        raise ValueError(BAD_GRANT)
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != HOST or parts.path != path or parts.fragment:
        raise ValueError(BAD_GRANT)
    query = parse_qs(parts.query, keep_blank_values=True, strict_parsing=True, max_num_fields=12)
    if any(len(values) != 1 or not values[0] for values in query.values()):
        raise ValueError(BAD_GRANT)
    if set(query) - {"X-Amz-Security-Token"} != FIELDS:
        raise ValueError(BAD_GRANT)
    issued = datetime.strptime(query["X-Amz-Date"][0], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    age = (datetime.now(UTC) - issued).total_seconds()
    required = ";".join(sorted({"host", *headers}))
    if (
        query.get("X-Amz-Algorithm") != ["AWS4-HMAC-SHA256"]
        or query.get("X-Amz-SignedHeaders") != [required]
        or not 0 <= age < int(query["X-Amz-Expires"][0]) <= min(ttl_limit, MAX_TTL)
        or not re.fullmatch(r"[0-9a-f]{64}", query["X-Amz-Signature"][0])
    ):
        raise ValueError(BAD_GRANT)
    return path + "?" + parts.query


def _length(response: http.client.HTTPResponse) -> int:
    """Require unambiguous fixed-length framing for nonempty S5 data objects."""
    length = response.getheader("Content-Length")
    if (
        response.getheader("Transfer-Encoding") is not None
        or not isinstance(length, str)
        or not re.fullmatch(r"[0-9]{1,20}", length)
        or int(length) == 0
    ):
        message = "missing or invalid destination Content-Length"
        raise ValueError(message)
    return int(length)


@dataclass
class _Endpoint:
    endpoint_url: str = ENDPOINT


def _release(response: http.client.HTTPResponse, connection: http.client.HTTPSConnection) -> None:
    try:
        response.close()
    finally:
        connection.close()


class _Stream:
    """Own the GET socket until explicit close, with fallback for abandoned readers."""

    def __init__(
        self, response: http.client.HTTPResponse, connection: http.client.HTTPSConnection
    ) -> None:
        self.response = response
        self._release = weakref.finalize(self, _release, response, connection)

    def read(self, amount: int) -> bytes:
        """Read a bounded portion of the verified response."""
        return self.response.read(amount)

    def close(self) -> None:
        """Release response and socket exactly once even on partial readback."""
        self._release()


class ScopedDestination:
    """Obtain one pre-signed request from an independent authorizer per operation."""

    def __init__(
        self,
        ca: Path,
        grant: Callable[[str, str, dict[str, str]], str],
        healthy: Callable[[], bool],
    ) -> None:
        """Trust the designated CA only; never load a writer credential."""
        self.meta: Meta = _Endpoint()
        self._tls = ssl.create_default_context(cafile=str(ca))
        self._grant = grant
        self._healthy = healthy

    def _gate(self) -> None:
        if self._healthy() is not True:
            raise RuntimeError(PAUSED)

    @contextmanager
    def _request(
        self, method: str, bucket: str, key: str, headers: dict[str, str]
    ) -> Iterator[http.client.HTTPSConnection]:
        if bucket != WORKSHOP_BUCKET or not re.fullmatch(KEY_PATTERN, key):
            raise ValueError(BAD_GRANT)
        self._gate()
        try:
            target = validated_target(
                self._grant(method, key, headers.copy()), f"/{bucket}/{key}", headers
            )
        except (ValueError, KeyError, TypeError, OSError, RuntimeError, http.client.HTTPException):
            raise ValueError(BAD_GRANT) from None
        conn = http.client.HTTPSConnection(HOST, context=self._tls, timeout=30)
        try:
            self._gate()
            conn.putrequest(method, target, skip_accept_encoding=True)
            for name, value in headers.items():
                conn.putheader(name, value)
            conn.endheaders()
            yield conn
        except BaseException:
            conn.close()
            raise
        else:
            if method == "PUT":
                conn.close()

    def put_object(self, **request: Unpack[Create]) -> dict[str, object]:
        """Stream exactly the approved length; never replay a failed request."""
        size = request["ContentLength"]
        checksum = request["ChecksumSHA256"]
        if (
            type(size) is not int
            or size < 1
            or request["IfNoneMatch"] != "*"
            or len(base64.b64decode(checksum, validate=True)) != hashlib.sha256().digest_size
        ):
            raise ValueError(BAD_GRANT)
        headers = {
            "content-length": str(size),
            "if-none-match": "*",
            "x-amz-checksum-sha256": checksum,
        }
        with self._request("PUT", request["Bucket"], request["Key"], headers) as conn:
            remaining = size
            while chunk := request["Body"].read():
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError(BAD_GRANT)
                self._gate()
                conn.send(chunk)
            if remaining:
                raise ValueError(BAD_GRANT)
            with conn.getresponse() as response:
                if response.status != http.client.OK:
                    message = f"destination PUT failed: HTTP {response.status}"
                    raise OSError(message)
                version = response.getheader("ETag")
                if not isinstance(version, str) or not re.fullmatch(ETAG, version):
                    message = "uncertain destination PUT: invalid ETag; refresh inventory"
                    raise ValueError(message)
        return {"ETag": version}

    def get_object(self, **request: Unpack[ObjectRequest]) -> dict[str, object]:
        """Hand ownership of a conditional response to the readback verifier."""
        tag: object = request["IfMatch"]
        if not isinstance(tag, str) or not re.fullmatch(ETAG, tag):
            raise ValueError(BAD_GRANT)
        with self._request("GET", request["Bucket"], request["Key"], {"if-match": tag}) as conn:
            response = conn.getresponse()
            if response.status != http.client.OK:
                response.close()
                message = f"destination GET failed: HTTP {response.status}"
                raise OSError(message)
            try:
                return {
                    "ETag": response.getheader("ETag"),
                    "ContentLength": _length(response),
                    "Body": _Stream(response, conn),
                }
            except BaseException:
                response.close()
                raise
