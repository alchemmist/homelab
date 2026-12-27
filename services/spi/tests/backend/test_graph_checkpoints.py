"""Isolated checkpoint contract tests using the real signer and an in-memory wire."""

import hashlib
import unittest
from typing import override

import pytest
from graph_checkpoints import GraphCheckpoints
from graph_contract import GraphError, canonical, parse_annotation
from s3_evidence import S3Evidence, StorageConflict, StoragePermanent, StorageTransient
from test_graph_contract import annotation, png

EVENT = "a" * 64
RENDER = "b" * 64
WHEN = "2026-12-18T10:09:43.123456+00:00"
CAPTURE = canonical({"specs": parse_annotation(annotation()), "observed_at": WHEN}).encode("ascii")


class Checkpoints(unittest.TestCase):
    """Never touch a real bucket or PVC."""

    @override
    def setUp(self) -> None:
        """Start with an empty private prefix."""
        self.objects: dict[str, bytes] = {}
        self.lost_response = True
        self.methods: list[str] = []
        self.status = 404
        self.client = GraphCheckpoints("access", "secret", transport=self.wire)

    def wire(
        self, method: str, path: str, headers: dict[str, str], body: bytes, seconds: float
    ) -> tuple[int, dict[str, str], bytes]:
        """Simulate conditional creation with an optional lost PUT response."""
        self.methods.append(method)
        assert seconds > 0
        assert path.startswith("/spi-evidence/spi-checkpoints/v1/")
        if method == "GET":
            return (200, {}, self.objects[path]) if path in self.objects else (self.status, {}, b"")
        assert method == "PUT"
        assert headers["If-None-Match"] == "*"
        assert path not in self.objects
        self.objects[path] = body
        if self.lost_response:
            raise TimeoutError
        return 200, {}, b""

    def test_confirmed_create(self) -> None:
        """Even a clean PUT response requires a verifying GET."""
        self.lost_response = False
        self.client.save(EVENT, None, CAPTURE, None)
        assert self.methods == ["GET", "PUT", "GET"]

    def test_expired_collection_budget(self) -> None:
        """An expired request cannot start a checkpoint read or write."""
        with pytest.raises(StorageTransient):
            self.client.load(EVENT, None, deadline=0)
        with pytest.raises(StorageTransient):
            self.client.save(EVENT, None, CAPTURE, None, deadline=0)
        assert not self.methods

    def test_roundtrip(self) -> None:
        """Replay original timestamps and bytes after a restart without overwrites."""
        assert self.client.load(EVENT, None) is None
        data = png()
        for _ in range(2):
            self.client.save(EVENT, None, CAPTURE, None)
            self.client.save(EVENT, RENDER, data, WHEN)
            self.client = GraphCheckpoints("access", "secret", transport=self.wire)
            assert self.client.load(EVENT, None) == (CAPTURE, None)
            assert self.client.load(EVENT, RENDER) == (data, WHEN)
        with pytest.raises(StorageConflict):
            self.client.save(EVENT, RENDER, data, WHEN.replace("123456", "654321"))
        with pytest.raises(StorageConflict):
            self.client.save(EVENT, None, CAPTURE.replace(b"Latency", b"Throughput"), None)

    def test_header_kind(self) -> None:
        """Reject wrong envelope types even with a valid key-bound checksum."""
        for render, header, data in (
            (None, WHEN.encode(), CAPTURE),
            (RENDER, b"", png()),
            (None, b"\xff", CAPTURE),
        ):
            key = f"spi-checkpoints/v1/{EVENT}/{render or 'capture'}"
            payload = header + b"\n" + data
            self.objects["/spi-evidence/" + key] = (
                hashlib.sha256(key.encode() + payload).digest() + payload
            )
            with pytest.raises(StoragePermanent):
                self.client.load(EVENT, render)

    def test_large_transient_body(self) -> None:
        """An injected transport returning an oversized 503 body still permits retries."""
        client = GraphCheckpoints(
            "access", "secret", transport=lambda *_: (503, {}, bytes(3 * 1024 * 1024))
        )
        with pytest.raises(StorageTransient):
            client.load(EVENT, None)

    def test_integrity(self) -> None:
        """A different key or altered byte must never be treated as a cache miss."""
        self.client.save(EVENT, None, CAPTURE, None)
        (path,) = self.objects
        self.objects[path.replace(EVENT, RENDER)] = self.objects[path]
        self.objects[path] += b"x"
        for event in (EVENT, RENDER):
            with pytest.raises(StoragePermanent):
                self.client.load(event, None)

    def test_render_integrity(self) -> None:
        """Swapping render digests within one event must not reuse a PNG."""
        self.client.save(EVENT, RENDER, png(), WHEN)
        other = "c" * 64
        path = f"/spi-evidence/spi-checkpoints/v1/{EVENT}/"
        self.objects[path + other] = self.objects[path + RENDER]
        with pytest.raises(StoragePermanent):
            self.client.load(EVENT, other)
        self.objects[path + RENDER] += b"x"
        with pytest.raises(StoragePermanent):
            self.client.load(EVENT, RENDER)

    def test_reject_invalid(self) -> None:
        """Reject unsafe paths, formats and ambiguous responses."""
        for bad in ("../spi/v1", "", EVENT + "\n"):
            with pytest.raises(StoragePermanent):
                self.client.load(EVENT, bad)
        with pytest.raises(StoragePermanent):
            self.client.save(EVENT, None, b"{}", None)
        with pytest.raises(StoragePermanent):
            self.client.save(EVENT, None, CAPTURE.replace(b'"panel_id":12', b'"panel_id":0'), None)
        with pytest.raises(GraphError):
            self.client.save(EVENT, RENDER, b"bad", WHEN)
        with pytest.raises(StoragePermanent):
            S3Evidence("a", "b", transport=self.wire).ensure_object(
                f"spi-checkpoints/v1/{EVENT}/capture", CAPTURE
            )
        self.status = 403
        with pytest.raises(StoragePermanent):
            self.client.load(EVENT, None)
        self.status = 503
        with pytest.raises(StorageTransient):
            self.client.load(EVENT, None)
        assert not self.objects
