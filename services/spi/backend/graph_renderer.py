"""Credential-isolated fixed-origin Grafana PNG renderer, shared by Telegram and SPI.

This module does not import service.py or open the SPI database. A gateway process
owns its own Grafana credential, policy and bounded cache, never worker secrets.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, NoReturn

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

type _Transport = Callable[[str, float], tuple[int, str, bytes]]


def _expire() -> NoReturn:
    """Mark an upstream fetch as expired by raising its reviewed timeout signal."""
    raise TimeoutError


GRAFANA_HOST = "kube-prometheus-stack-grafana.cattle-monitoring-system.svc.cluster.local"
MAX_REQUEST_BYTES = 32768
TOKEN_MIN_PRINTABLE_ORD = 33
TOKEN_MAX_PRINTABLE_ORD = 126
CACHE_TTL_SECONDS = 3600
HTTP_OK = 200
MAX_RENDER_SECONDS = 20


class Renderer:
    """Render Grafana PNGs for the bounded caller set.

    The policy is generated from Git-owned graph inventory,
    not alert input.
    """

    _cache: OrderedDict[str, tuple[float, tuple[bytes, str]]]
    _inflight: dict[str, threading.Event]

    def __init__(
        self,
        token: str,
        policy: dict[str, list[str]],
        *,
        transport: _Transport | None = None,
        clock: Callable[[], float] = time.monotonic,
        cache_bytes: int = 16 * 1024 * 1024,
    ) -> None:
        """Validate the gateway credential and the reviewed panel policy."""
        if not token or any(
            ord(c) < TOKEN_MIN_PRINTABLE_ORD or ord(c) > TOKEN_MAX_PRINTABLE_ORD for c in token
        ):
            msg = "GRAPH_CONFIGURATION_INVALID"
            raise ValueError(msg)
        if not policy:
            msg = "GRAPH_CONFIGURATION_INVALID"
            raise ValueError(msg)
        for names in policy.values():
            if any(not isinstance(n, str) for n in names):
                msg = "GRAPH_CONFIGURATION_INVALID"
                raise ValueError(msg)
        if type(cache_bytes) is not int or not MAX_PNG_BYTES <= cache_bytes <= 64 * 1024 * 1024:
            msg = "GRAPH_CONFIGURATION_INVALID"
            raise ValueError(msg)
        self._token, self._policy, self._transport = token, policy, transport
        self._clock, self._cache_limit = clock, cache_bytes
        self._cache, self._bytes = OrderedDict(), 0
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(2)
        self._spi = threading.BoundedSemaphore(1)
        self._inflight = {}

    def _wire(self, path: str, seconds: float) -> tuple[int, str, bytes]:
        connection = HTTPConnection(GRAFANA_HOST, 80, timeout=seconds)
        connection.budget = seconds
        response = None
        try:
            connection.request(
                "GET",
                path,
                headers={
                    "Authorization": "Bearer " + self._token,
                    "Accept": "image/png",
                    "Connection": "close",
                },
            )
            response = connection.getresponse()
            body = response.read(MAX_PNG_BYTES + 1)
            return response.status, response.getheader("Content-Type", ""), body
        finally:
            if response is not None:
                response.close()
            connection.close()

    def _cached(self, digest: str) -> tuple[bytes, str] | None:
        item = self._cache.get(digest)
        if item and self._clock() - item[0] >= CACHE_TTL_SECONDS:
            self._bytes -= len(item[1][0])
            del self._cache[digest]
            item = None
        if item:
            self._cache.move_to_end(digest)
            return item[1]
        return None

    def _render_target(self, request: Mapping[str, object]) -> tuple[str, str]:
        """Validate the request digest and authorize the panel before any IO."""
        if not isinstance(request, dict) or len(canonical(request)) > MAX_REQUEST_BYTES:
            raise GraphError
        if set(request) != {
            "version",
            "dashboard_uid",
            "panel_id",
            "variables",
            "from_ms",
            "to_ms",
            "width",
            "height",
            "theme",
            "mode",
            "digest",
        }:
            raise GraphError
        if (
            type(request["version"]) is not int
            or request["version"] != 1
            or request["mode"] not in ("onset", "ongoing", "resolved")
        ):
            raise GraphError
        digest = request["digest"]
        expected = hashlib.sha256(
            canonical({k: v for k, v in request.items() if k != "digest"}).encode("ascii")
        ).hexdigest()
        if (
            not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not hmac.compare_digest(digest, expected)
        ):
            raise GraphError
        path = render_path(request)
        key = request["dashboard_uid"] + ":" + str(request["panel_id"])
        if key not in self._policy or sorted(request["variables"]) != sorted(self._policy[key]):
            msg = "PANEL_NOT_ALLOWED"
            raise GraphError(msg)
        return digest, path

    def _fetch_png(self, path: str, deadline: float) -> bytes:
        """Fetch within the remaining time and reject invalid upstream status or MIME."""
        try:
            remaining = deadline - self._clock()
            if remaining <= 0:
                _expire()
            status, mime, body = (self._transport or self._wire)(path, remaining)
            if self._clock() > deadline:
                _expire()
        except TimeoutError:
            msg = "RENDER_TIMEOUT"
            raise GraphError(msg) from None
        except (OSError, ValueError, http.client.HTTPException):
            msg = "RENDER_FAILED"
            raise GraphError(msg) from None
        if status != HTTP_OK or mime.split(";")[0].strip().lower() != "image/png":
            msg = "RENDER_FAILED"
            raise GraphError(msg)
        return body

    def _wait_for_render(
        self, existing: threading.Event, digest: str, deadline: float
    ) -> tuple[bytes, str]:
        """Wait for the leader without holding the cache lock or extending the deadline."""
        if not existing.wait(max(0, deadline - self._clock())):
            msg = "RENDER_TIMEOUT"
            raise GraphError(msg)
        with self._lock:
            cached = self._cached(digest)
        if cached:
            return cached
        msg = "RENDER_FAILED"
        raise GraphError(msg)

    def _store_result(self, digest: str, result: tuple[bytes, str]) -> None:
        """Publish the completed render and evict oldest entries under one lock."""
        with self._lock:
            self._cache[digest] = (self._clock(), result)
            self._bytes += len(result[0])
            while self._bytes > self._cache_limit:
                _, (_, (old, _)) = self._cache.popitem(last=False)
                self._bytes -= len(old)

    def render(
        self, request: Mapping[str, object], *, caller: str, seconds: float
    ) -> tuple[bytes, str]:
        """Render one PNG, storing immutable serialized metadata.

        Callers receive an independent copy of the result.
        """
        if (
            caller not in ("telegram", "spi")
            or type(seconds) not in (int, float)
            or not 0 < seconds <= MAX_RENDER_SECONDS
        ):
            raise GraphError
        digest, path = self._render_target(request)
        deadline = self._clock() + seconds
        with self._lock:
            cached = self._cached(digest)
            if cached:
                return cached
            existing = self._inflight.get(digest)
            if existing is None:
                existing = threading.Event()
                self._inflight[digest] = existing
                leader = True
            else:
                leader = False
        if not leader:
            return self._wait_for_render(existing, digest, deadline)
        spi_slot = slot = False
        try:
            if caller == "spi":
                spi_slot = self._spi.acquire(blocking=False)
                if not spi_slot:
                    msg = "BUSY"
                    raise GraphError(msg)
            slot = self._slots.acquire(blocking=False)
            if not slot:
                msg = "BUSY"
                raise GraphError(msg)
            body = self._fetch_png(path, deadline)
            metadata = validate_png(body)
            metadata.update(
                {
                    "render_digest": digest,
                    "from_ms": request["from_ms"],
                    "to_ms": request["to_ms"],
                    "mode": request["mode"],
                }
            )
            result = (body, canonical(metadata))
            self._store_result(digest, result)
            return result
        finally:
            if slot:
                self._slots.release()
            if spi_slot:
                self._spi.release()
            with self._lock:
                self._inflight.pop(digest, None)
                existing.set()
