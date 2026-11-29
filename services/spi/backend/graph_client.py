"""Bounded internal graph gateway client; no arbitrary URL or ambient credentials."""

from __future__ import annotations

import hmac
import http.client
import json
import re
import time
from collections.abc import Callable, Mapping
from typing import cast

from graph_contract import MAX_PNG_BYTES, GraphError, canonical, render_path, validate_png
from s3_evidence import HTTPConnection

_Wire = Callable[[dict[str, object], float], tuple[int, Mapping[str, str], bytes]]

GATEWAY_HOST = "socrat-alert-graphs.cattle-monitoring-system.svc.cluster.local"


class GraphClient:
    def __init__(self, token: str, *, transport: _Wire | None = None) -> None:
        if (
            not isinstance(token, str)
            or not 16 <= len(token) <= 4096
            or any(ord(c) < 33 or ord(c) > 126 for c in token)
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

    def render(
        self, request: dict[str, object], *, seconds: float = 20
    ) -> tuple[bytes, dict[str, object]]:
        if type(seconds) not in (int, float) or not 0 < seconds <= 20:
            raise GraphError()
        declared = request.get("digest")
        if not isinstance(declared, str) or not re.fullmatch(r"[0-9a-f]{64}", declared):
            raise GraphError()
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
        if status != 200:
            code = "RENDER_FAILED"
            if len(body) <= 4096:
                try:
                    candidate = json.loads(body).get("code")
                    if candidate in (
                        "BUSY",
                        "RENDER_TIMEOUT",
                        "MISSING_LABEL",
                        "PANEL_NOT_ALLOWED",
                        "INVALID_SPEC",
                    ):
                        code = candidate
                except (ValueError, AttributeError, TypeError):
                    pass
            raise GraphError(code)
        if headers.get("content-type", "").split(";")[0].strip().lower() != "image/png":
            msg = "RENDER_FAILED"
            raise GraphError(msg)
        meta = validate_png(body)
        checksum = headers.get("x-content-sha256", "")
        digest = headers.get("x-render-digest", "")
        if (
            not isinstance(checksum, str)
            or not re.fullmatch(r"[0-9a-f]{64}", checksum)
            or not isinstance(digest, str)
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
