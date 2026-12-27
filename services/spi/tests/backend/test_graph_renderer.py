"""Offline graph renderer contract: caching, single-flight, and gateway auth.

Gateway route stakes — auth failures, rejects and successes are pinned
by code. The primary budget for a realistic telegram render is fifteen
seconds. An invalid upstream response is never cached: every retry
re-renders. The cache entry lives one hour; a probe past that bound
must re-fetch.
"""

import hashlib
import http.client
import json
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, cast, override

import pytest

if TYPE_CHECKING:
    from services.spi.backend.graph_contract import GraphError, canonical, resolve
    from services.spi.backend.graph_gateway import Server, secret
    from services.spi.backend.graph_renderer import Renderer
    from services.spi.tests.backend.test_graph_contract import graph, png
else:
    from graph_contract import GraphError, canonical, resolve
    from graph_gateway import Server, secret
    from graph_renderer import Renderer
    from test_graph_contract import graph, png


class RecordingTransport:
    """Wire stub that counts upstream calls and replays one pinned response."""

    def __init__(self, response: tuple[int, str, bytes]) -> None:
        """Store the pinned upstream response triple."""
        self.response = response
        self.calls = 0

    def __call__(self, *_args: object) -> tuple[int, str, bytes]:
        """Record one upstream call and replay the pinned response."""
        self.calls += 1
        return self.response


AUTH_FAILURE_STATUS = 401
CONTRACT_REJECT_STATUS = 422
RENDER_OK_STATUS = 200
TELEGRAM_PRIMARY_BUDGET_SECONDS = 15
INVALID_RENDER_ATTEMPTS = 2
HOUR_CACHE_EXPIRY_MARK = 3601


def cache_and_inflight(engine: Renderer) -> tuple[int, int]:
    """Return the renderer cache and in-flight sizes without widening its API."""
    internals = vars(engine)
    return len(cast("dict[str, object]", internals["_cache"])), len(
        cast("dict[str, object]", internals["_inflight"])
    )


class RendererTests(unittest.TestCase):
    """Caching, deadline, single-flight and gateway contracts of the renderer."""

    raw: bytes

    @override
    def setUp(self) -> None:
        """Build the request fixture and an empty wire-call log."""
        self.raw = png()
        self.request = resolve(
            graph(),
            {"service": "api"},
            starts_at="2026-11-08T12:00:00Z",
            observed_at="2026-11-08T12:02:00Z",
        )
        self.calls: list[str] = []

    def wire(self, path: str, _seconds: float) -> tuple[int, str, bytes]:
        """Record one wire call and return the fixture PNG."""
        self.calls.append(path)
        return 200, "image/png", self.raw

    def renderer(
        self,
        *,
        transport: Callable[[str, float], tuple[int, str, bytes]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> Renderer:
        """Build a renderer over the fixture wire, honouring transport/clock overrides."""
        return Renderer(
            "private-test-token",
            {"service-health:12": ["service"]},
            transport=transport if transport is not None else self.wire,
            clock=clock,
        )

    def test_render_and_cache(self) -> None:
        """The first render ships the fixture and every later render reuses it."""
        engine = self.renderer()
        body, meta = engine.render(self.request, caller="telegram", seconds=4)
        assert body == self.raw
        assert json.loads(meta)["sha256"] == hashlib.sha256(body).hexdigest()
        assert engine.render(self.request, caller="spi", seconds=20) == (body, meta)
        assert len(self.calls) == 1
        assert "private" not in self.calls[0]

    def test_cache_expiry(self) -> None:
        """A cache entry older than the hour is fetched again."""
        now = [0]
        engine = self.renderer(clock=lambda: now[0])
        engine.render(self.request, caller="spi", seconds=20)
        now[0] = HOUR_CACHE_EXPIRY_MARK
        engine.render(self.request, caller="spi", seconds=20)
        assert len(self.calls) == INVALID_RENDER_ATTEMPTS

    def test_policy_and_digest_before_network(self) -> None:
        """Policy and digest are validated before any network use."""
        for key, value in [("panel_id", 13), ("digest", "fake"), ("version", True)]:
            req = {**self.request, key: value}
            if key == "panel_id":
                req["digest"] = hashlib.sha256(
                    canonical({k: v for k, v in req.items() if k != "digest"}).encode()
                ).hexdigest()
            with self.subTest(key=key), pytest.raises(GraphError):
                self.renderer().render(req, caller="spi", seconds=20)
        assert self.calls == []

    def test_invalid_upstreams_never_cached(self) -> None:
        """Invalid upstream responses raise twice and never enter the cache."""
        for response in [
            (302, "image/png", self.raw),
            (200, "text/html", b"login"),
            (200, "image/png", b"not a png"),
        ]:
            wires = RecordingTransport(response)
            engine = self.renderer(transport=wires)
            for _ in range(INVALID_RENDER_ATTEMPTS):
                with pytest.raises(GraphError):
                    engine.render(self.request, caller="spi", seconds=20)
            assert wires.calls == INVALID_RENDER_ATTEMPTS

    def test_total_deadline(self) -> None:
        """A deadline passed mid-render fails and leaves no cache and no flight."""
        now = [0]

        def slow(*_args: object) -> tuple[int, str, bytes]:
            now[0] += 21
            return 200, "image/png", self.raw

        engine = self.renderer(transport=slow, clock=lambda: now[0])
        with pytest.raises(GraphError, match="RENDER_TIMEOUT"):
            engine.render(self.request, caller="spi", seconds=20)
        cached, inflight = cache_and_inflight(engine)
        assert cached == 0
        assert inflight == 0

    def test_spi_cannot_consume_telegram_reserved_slot(self) -> None:
        """SPI requests may not consume the telegram-reserved slot."""
        started, release = threading.Event(), threading.Event()

        def blocking(*_args: object) -> tuple[int, str, bytes]:
            if not started.is_set():
                started.set()
                release.wait(3)
            return 200, "image/png", self.raw

        engine = self.renderer(transport=blocking)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(engine.render, self.request, caller="spi", seconds=20)
            try:
                assert started.wait(2)
                other = dict(self.request, mode="resolved")
                other["digest"] = hashlib.sha256(
                    canonical({k: v for k, v in other.items() if k != "digest"}).encode()
                ).hexdigest()
                with pytest.raises(GraphError, match="BUSY"):
                    engine.render(other, caller="spi", seconds=20)
                assert engine.render(other, caller="telegram", seconds=4)[0] == self.raw
                assert not first.done()
                release.set()
                first.result(timeout=3)
            finally:
                release.set()

    def test_single_flight(self) -> None:
        """Concurrent renders of one request share the single in-flight request."""
        started, release, follower = threading.Event(), threading.Event(), threading.Event()
        served: list[int] = []

        def blocking(*_args: object) -> tuple[int, str, bytes]:
            served.append(1)
            started.set()
            release.wait(3)
            return 200, "image/png", self.raw

        engine = self.renderer(transport=blocking)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(engine.render, self.request, caller="spi", seconds=20)
            assert started.wait(2)

            def follow() -> object:
                follower.set()
                return engine.render(self.request, caller="telegram", seconds=4)

            second = pool.submit(follow)
            assert follower.wait(2)
            release.set()
            assert first.result(timeout=3) == second.result(timeout=3)
        assert len(served) == 1

    def test_gateway_auth_and_exact_png(self) -> None:
        """The gateway checks bearer auth and returns exactly the rendered PNG."""
        server = Server(
            ("127.0.0.1", 0), self.renderer(), {"telegram": "test-tg", "spi": "test-spi"}
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def post(
            auth: str, payload: str | bytes | None = None, path: str = "/v1/render"
        ) -> tuple[int, dict[str, str], bytes]:
            connection = http.client.HTTPConnection(
                cast("str", server.server_address[0]), server.server_address[1], timeout=3
            )
            try:
                connection.request(
                    "POST",
                    path,
                    body=payload if payload is not None else canonical(self.request),
                    headers={"Authorization": auth, "Content-Type": "application/json"},
                )
                r = connection.getresponse()
                return r.status, dict(r.getheaders()), r.read()
            finally:
                connection.close()

        try:
            assert post("Bearer wrong")[0] == AUTH_FAILURE_STATUS
            assert post("Bearer test-tg", b"{}")[0] == CONTRACT_REJECT_STATUS
            status, headers, body = post("Bearer test-tg")
            assert status == RENDER_OK_STATUS
            assert body == self.raw
            assert headers["X-Content-SHA256"] == hashlib.sha256(body).hexdigest()
            assert headers["Cache-Control"] == "no-store"
            primary = {
                "annotation": canonical(
                    {"version": 1, "graphs": [graph(), graph(id="context", panel_id=13)]}
                ),
                "labels": {"service": "api"},
                "starts_at": "2026-11-08T12:00:00Z",
                "observed_at": "2026-11-08T12:02:00Z",
                "ends_at": None,
                "status": "firing",
            }
            status, headers, body = post("Bearer test-tg", canonical(primary), "/v1/primary")
            assert status == RENDER_OK_STATUS
            assert body == self.raw
            assert headers["X-Graph-Mode"] == "onset"
            assert headers["X-Render-Digest"] == self.request["digest"]
            assert len(self.calls) == 1
            assert (
                post("Bearer test-tg", canonical({**primary, "labels": {}}), "/v1/primary")[0]
                == CONTRACT_REJECT_STATUS
            )
            assert (
                post(
                    "Bearer test-tg",
                    canonical({**primary, "url": "https://invalid.example"}),
                    "/v1/primary",
                )[0]
                == CONTRACT_REJECT_STATUS
            )

        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)

    def test_primary_gateway_allows_realistic_telegram_render_time(self) -> None:
        """A 4.5-second render failed under the old 4s gateway budget, not under 15s."""
        now = [0.0]
        budgets: list[float] = []

        def slow(_path: str, seconds: float) -> tuple[int, str, bytes]:
            budgets.append(seconds)
            now[0] += 4.5
            return 200, "image/png", self.raw

        engine = self.renderer(transport=slow, clock=lambda: now[0])
        server = Server(("127.0.0.1", 0), engine, {"telegram": "test-tg", "spi": "test-spi"})
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        connection = http.client.HTTPConnection(
            cast("str", server.server_address[0]), server.server_address[1], timeout=3
        )
        payload = {
            "annotation": canonical({"version": 1, "graphs": [graph()]}),
            "labels": {"service": "api"},
            "starts_at": "2026-11-08T12:00:00Z",
            "observed_at": "2026-11-08T12:02:00Z",
            "ends_at": None,
            "status": "firing",
        }
        try:
            connection.request(
                "POST",
                "/v1/primary",
                body=canonical(payload),
                headers={"Authorization": "Bearer test-tg", "Content-Type": "application/json"},
            )
            response = connection.getresponse()
            assert response.status == RENDER_OK_STATUS
            assert response.read() == self.raw
            assert budgets == [TELEGRAM_PRIMARY_BUDGET_SECONDS]
        finally:
            connection.close()
            server.shutdown()
            server.server_close()
            thread.join(3)

    def test_secret_file_permissions(self) -> None:
        """Only owner-readable token files are accepted as secrets."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "token"
            path.write_text("synthetic-token-only")
            path.chmod(0o600)
            assert secret(str(path)) == "synthetic-token-only"
            path.chmod(0o644)
            with pytest.raises(ValueError, match="GRAPH_CONFIGURATION_INVALID"):
                secret(str(path))


if __name__ == "__main__":
    unittest.main()
