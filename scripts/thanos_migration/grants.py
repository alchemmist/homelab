"""Authorize individual S5 operations from independent, operator-owned evidence."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, TypedDict, Unpack

from .readback import ENDPOINT, ETAG
from .source import WORKSHOP_BUCKET
from .stage import KEY_PATTERN, PAUSED
from .transport import BAD_GRANT, validated_target

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from .source import Meta
    from .transfer import Version

TTL_SECONDS = 10
DENIED = "outside approved migration scope"


class SignRequest(TypedDict):
    """Required SDK presigning arguments."""

    Params: dict[str, object]
    ExpiresIn: int


class Signer(Protocol):
    """The trusted side supplies a path-style, destination-only SigV4 presigner."""

    meta: Meta

    def generate_presigned_url(self, operation: str, /, **request: Unpack[SignRequest]) -> str:
        """Sign locally without returning any writer credentials to the worker."""
        ...


@dataclass(frozen=True)
class Approval:
    """Bind one reviewed source version and digest to optional create permission."""

    size: int
    source_etag: str
    sha256: str
    allow_create: bool = False

    def __post_init__(self) -> None:
        """Reject incomplete source evidence before authorizing a batch."""
        if (
            type(self.size) is not int
            or self.size < 1
            or not re.fullmatch(ETAG, self.source_etag)
            or not re.fullmatch(r"[a-f0-9]{64}", self.sha256)
        ):
            raise ValueError(DENIED)

    def bindings(
        self, method: str, candidate: Version | None
    ) -> tuple[str, dict[str, object], dict[str, str]]:
        """Derive all signed conditions from trusted evidence, never worker inputs."""
        if method == "GET" and candidate is not None:
            length, version = candidate
            if type(length) is int and length == self.size and re.fullmatch(ETAG, version):
                return "get_object", {"IfMatch": version}, {"if-match": version}
        if method == "PUT" and self.allow_create is True and candidate is None:
            checksum = base64.b64encode(bytes.fromhex(self.sha256)).decode("ascii")
            return (
                "put_object",
                {"IfNoneMatch": "*", "ContentLength": self.size, "ChecksumSHA256": checksum},
                {
                    "if-none-match": "*",
                    "content-length": str(self.size),
                    "x-amz-checksum-sha256": checksum,
                },
            )
        raise ValueError(DENIED)


class BatchIssuer:
    """Keep the signer, reviewed batch and independent observers outside the worker."""

    def __init__(
        self,
        signer: Signer,
        approved: Mapping[str, Approval],
        healthy: Callable[[], bool],
        refresh: Callable[[str], tuple[Version, Version | None]],
    ) -> None:
        """Require refresh to reject changed block eligibility and ambiguous absence."""
        self._scope = dict(approved)
        if any(not re.fullmatch(KEY_PATTERN, key) for key in self._scope):
            raise ValueError(DENIED)
        self._signer = signer
        self._healthy = healthy
        self._refresh = refresh

    def _gate(self) -> None:
        if self._healthy() is not True:
            raise RuntimeError(PAUSED)
        if self._signer.meta.endpoint_url.rstrip("/") != ENDPOINT:
            raise ValueError(DENIED)

    def __call__(self, method: str, key: str, headers: dict[str, str]) -> str:
        """Return a short-lived secret only after rechecking eligibility and health."""
        self._gate()
        approval = self._scope.get(key)
        if approval is None or method not in {"PUT", "GET"}:
            raise ValueError(DENIED)
        source, candidate = self._refresh(key)
        if source != (approval.size, approval.source_etag):
            raise ValueError(DENIED)
        operation, params, expected = approval.bindings(method, candidate)
        if headers != expected:
            raise ValueError(DENIED)
        self._gate()
        try:
            url = self._signer.generate_presigned_url(
                operation,
                Params={"Bucket": WORKSHOP_BUCKET, "Key": key, **params},
                ExpiresIn=TTL_SECONDS,
            )
            validated_target(url, f"/{WORKSHOP_BUCKET}/{key}", expected, ttl_limit=TTL_SECONDS)
        except (ValueError, KeyError, TypeError, OSError, RuntimeError):
            raise ValueError(BAD_GRANT) from None
        self._gate()
        return url
