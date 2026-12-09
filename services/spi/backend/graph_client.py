"""Bounded internal graph gateway client; no arbitrary URL or ambient credentials."""

from __future__ import annotations

import hmac
import http.client
import json
import re
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from services.spi.backend.graph_contract import (
        MAX_PNG_BYTES,
        GraphError,
        canonical,
        render_path,
        validate_png,
    )
else:
    from graph_contract import MAX_PNG_BYTES, GraphError, canonical, render_path, validate_png
if TYPE_CHECKING:
    from services.spi.backend.s3_evidence import HTTPConnection
else:
    from s3_evidence import HTTPConnection

_Wire = Callable[[dict[str, object], float], tuple[int, Mapping[str, str], bytes]]

GATEWAY_HOST = "socrat-alert-graphs.cattle-monitoring-system.svc.cluster.local"
TOKEN_MIN_CHARS = 16
TOKEN_MAX_CHARS = 4096
TOKEN_MIN_CODEPOINT = 33
TOKEN_MAX_CODEPOINT = 126
HTTP_OK = 200
MAX_RENDER_SECONDS = 20
MAX_ERROR_BODY_BYTES = 4096


class GraphClient:
    """Bounded forwarder of one render request to the internal gateway."""

    def __init__(self, token: object, *, transport: _Wire | None = None) -> None:
        """Store one printable bearer token plus the injectable wire transport."""
        if (
            not isinstance(token, str)
            or not TOKEN_MIN_CHARS <= len(token) <= TOKEN_MAX_CHARS
            or any(ord(c) < TOKEN_MIN_CODEPOINT or ord(c) > TOKEN_MAX_CODEPOINT for c in token)
        ):
            msg = "GRAPH_CONFIGURATION_INVALID"
            raise ValueError(msg)
        self._token, self._transport = token, transport

    def _wire(
        self, request: dict[str, object], seconds: float
    ) -> tuple[int, dict[str, str], bytes]:
        conn = HTTPConnection(GATEWAY_HOST, 8080, timeout=seconds)
        conn.budget = seconds
        response = None
        try:
            conn.request(
                "POST",
                "/v1/render",
                body=canonical(request).encode("ascii"),
                headers={
                    "Authorization": "Bearer " + self._token,
                    "Content-Type": "application/json",
                    "Accept": "image/png",
                    "Connection": "close",
                },
            )
            response = conn.getresponse()
            body = response.read(MAX_PNG_BYTES + 1)
            headers = {str(key).lower(): str(value) for key, value in response.getheaders()}
            return response.status, headers, body
        finally:
            if response is not None:
                response.close()
            conn.close()

    def _upstream_error_code(self, body: bytes) -> str:
        """Decode one typed upstream error code from the bounded error body."""
        code = "RENDER_FAILED"
        if len(body) <= MAX_ERROR_BODY_BYTES:
            try:
                candidate = json.loads(body).get("code")
            except (ValueError, AttributeError, TypeError):
                candidate = None
            if candidate in (
                "BUSY",
                "RENDER_TIMEOUT",
                "MISSING_LABEL",
                "PANEL_NOT_ALLOWED",
                "INVALID_SPEC",
            ):
                code = cast("str", candidate)
        return code

    def render(
        self, request: dict[str, object], *, seconds: float = MAX_RENDER_SECONDS
    ) -> tuple[bytes, dict[str, object]]:
        """Render one graph request and return the verified PNG with its metadata."""
        if type(seconds) not in (int, float) or not 0 < seconds <= MAX_RENDER_SECONDS:
            raise GraphError
        declared = request.get("digest")
        if not isinstance(declared, str) or not re.fullmatch(r"[0-9a-f]{64}", declared):
            raise GraphError
        render_path(request)
        started = time.monotonic()
        try:
            status, headers, body = (self._transport or self._wire)(request, seconds)
        except TimeoutError:
            msg = "RENDER_TIMEOUT"
            raise GraphError(msg) from None
        except (OSError, http.client.HTTPException):
            msg = "RENDER_FAILED"
            raise GraphError(msg) from None
        if time.monotonic() - started > seconds:
            msg = "RENDER_TIMEOUT"
            raise GraphError(msg)
        if status != HTTP_OK:
            raise GraphError(self._upstream_error_code(body))
        if headers.get("content-type", "").split(";")[0].strip().lower() != "image/png":
            msg = "RENDER_FAILED"
            raise GraphError(msg)
        meta = validate_png(body)
        checksum = headers.get("x-content-sha256", "")
        digest = headers.get("x-render-digest", "")
        if (
            not re.fullmatch(r"[0-9a-f]{64}", checksum)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not hmac.compare_digest(checksum, cast("str", meta["sha256"]))
            or not hmac.compare_digest(digest, declared)
        ):
            msg = "IMAGE_INTEGRITY"
            raise GraphError(msg)
        meta.update(
            {
                "render_digest": request["digest"],
                "from_ms": request["from_ms"],
                "to_ms": request["to_ms"],
                "mode": request["mode"],
            }
        )
        return body, meta
