"""Tests for the RustFS S3 gateway."""

import datetime
import hashlib
import http.client
import importlib.util
import io
import threading
import unittest
from email.message import Message
from pathlib import Path
from typing import ClassVar, Protocol

import pytest

spec = importlib.util.spec_from_file_location(
    "gateway",
    Path(__file__).resolve().parents[2] / "services/rustfs_gateway/gateway.py",
)
if spec is None or spec.loader is None:
    msg = "Gateway module under test is not loadable"
    raise RuntimeError(msg)
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
BASE = "/spi/v1/" + "a" * 64 + "/" + "b" * 64 + "/"


class _Responder(Protocol):
    """Callable shape of the local gateway request helper."""

    def __call__(
        self,
        path: str,
        headers: dict[str, str] | None = None,
        method: str = "GET",
    ) -> tuple[int, dict[str, str], bytes]:
        """Issue one HTTP request against the local gateway server."""
        ...


UNAUTHORIZED_STATUS = 401
MISDIRECTED_REQUEST_STATUS = 421
REDIRECT_STATUS = 302
PERMANENT_REDIRECT_STATUS = 308
NOT_FOUND_STATUS = 404
OK_STATUS = 200
METHOD_NOT_ALLOWED_STATUS = 405


class Tests(unittest.TestCase):
    """Validate RustFS gateway key-path handling."""

    def test_paths(self) -> None:
        assert g.valid_key(BASE + "manifest.json") == (BASE + "manifest.json")[1:]
        assert g.valid_key(BASE + "E001-test.json")
        for tail in [
            "../manifest.json",
            "%2e%2e/a",
            "E001-a%2fb",
            "E001-a?x=1",
            "E001-a#x",
            "E001-a\\b",
            "E001-a..b",
            "E001-é",
            "manifest.json/",
        ]:
            with (
                self.subTest(tail=tail),
                pytest.raises(ValueError, match="invalid key"),
            ):
                g.valid_key(BASE + tail)

    def test_sign_vector(self) -> None:
        """Verify signature determinism and request binding.

        The OpenSSL canonical vector below is independent.
        """
        headers = g.sign(
            "GET",
            "http://rustfs:9000/spi-evidence/a",
            "AKID",
            "secret",
            now=datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC),
        )
        assert headers["x-amz-date"] == "20260102T030405Z"
        assert headers["x-amz-content-sha256"] == hashlib.sha256(b"").hexdigest()
        assert "Credential=AKID/20260102/us-east-1/s3/aws4_request" in headers["Authorization"]
        assert (
            headers["Authorization"]
            != g.sign(
                "GET",
                "http://rustfs:9000/spi-evidence/b",
                "AKID",
                "secret",
                now=datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC),
            )["Authorization"]
        )
        for url in [
            "http://rustfs:9000/a?x=1",
            "http://user@rustfs/a",
            "http://rustfs/a#frag",
        ]:
            with pytest.raises(ValueError, match="invalid upstream"):
                g.sign("GET", url, "a", "b")

    def test_bounded(self) -> None:
        class Response(io.BytesIO):
            status = 200
            headers = Message()

        r = Response(b"abc")
        r.headers["Content-Length"] = "3"
        assert g.bounded(r) == b"abc"
        for length, body in [
            ("2", b"abc"),
            ("4", b"abc"),
            (str(g.MAX_BYTES + 1), b""),
            ("-1", b""),
            ("", b""),
        ]:
            r = Response(body)
            r.headers = Message()
            r.headers["Content-Length"] = length
            with pytest.raises(ValueError, match=r"invalid length|length mismatch"):
                g.bounded(r)

    def require_legacy_not_found(self, request: _Responder) -> None:
        """Assert the legacy hostname answers 404 without Location for bad paths."""
        for path in [
            "/",
            "/other",
            BASE + "manifest.json?token=secret",
            BASE + "%2e%2e/a",
            BASE + "E001-a%2fb",
            "//evil.invalid/" + BASE,
        ]:
            status, headers, _ = request(path, {"Host": g.LEGACY_HOST})
            assert status == NOT_FOUND_STATUS
            assert "Location" not in headers

    def test_http_auth_and_exact_bytes(self) -> None:
        class Reader:
            calls: ClassVar[list[object]] = []

            def authorization(self, cookie: object) -> int:
                return 200 if cookie == "valid=1" else 401

            def read(self, key: object) -> bytes:
                self.calls.append(key)
                return b'{"x":1}\n'

        reader = Reader()
        server = g.http.server.HTTPServer(("127.0.0.1", 0), g.Handler)
        server.reader = reader
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:

            def request(
                path: str,
                headers: dict[str, str] | None = None,
                method: str = "GET",
            ) -> tuple[int, dict[str, str], bytes]:
                host, port = server.server_address
                conn = http.client.HTTPConnection(host, port, timeout=2)
                conn.request(method, path, headers={"Host": g.HOST} | (headers or {}))
                response = conn.getresponse()
                data = response.read()
                result = (response.status, dict(response.getheaders()), data)
                conn.close()
                return result

            assert request("/bad", {"X-authentik-username": "owner"})[0] == UNAUTHORIZED_STATUS
            assert request(BASE + "manifest.json")[0] == UNAUTHORIZED_STATUS
            assert reader.calls == []
            assert (
                request(
                    BASE + "manifest.json",
                    {"Accept": "text/html", "Host": "evil.invalid"},
                )[0]
                == MISDIRECTED_REQUEST_STATUS
            )
            status, headers, _ = request(
                BASE + "manifest.json",
                {"Accept": "text/html", "X-Forwarded-Host": "evil.invalid"},
            )
            assert status == REDIRECT_STATUS
            location = g.urllib.parse.urlsplit(headers["Location"])
            assert location.scheme + "://" + location.netloc == g.ORIGIN
            assert location.path == "/outpost.goauthentik.io/start"
            assert g.urllib.parse.parse_qs(location.query) == {
                "rd": [g.ORIGIN + BASE + "manifest.json"]
            }
            assert headers["Cache-Control"] == "no-store"
            assert (
                request(BASE + "manifest.json", {"Accept": "text/html"}, "HEAD")[0]
                == UNAUTHORIZED_STATUS
            )
            for path in [
                "/bad",
                "//evil.invalid/a",
                BASE + "manifest.json?rd=https://evil.invalid",
                BASE + "%2e%2e/a",
            ]:
                status, headers, _ = request(path, {"Accept": "text/html"})
                assert status == UNAUTHORIZED_STATUS
                assert "Location" not in headers
            assert reader.calls == []
            for method in ("GET", "HEAD"):
                status, headers, body = request(
                    BASE + "E001-safe.json",
                    {"Host": g.LEGACY_HOST, "X-Forwarded-Host": "evil.invalid"},
                    method,
                )
                assert status == PERMANENT_REDIRECT_STATUS
                assert headers["Location"] == g.ORIGIN + BASE + "E001-safe.json"
                assert body == b""
            self.require_legacy_not_found(request)
            assert reader.calls == []
            assert request("/bad", {"Cookie": "valid=1"})[0] == NOT_FOUND_STATUS
            status, headers, data = request(BASE + "manifest.json", {"Cookie": "valid=1"})
            assert status == OK_STATUS
            assert data == b'{"x":1}\n'
            assert headers["X-Content-Type-Options"] == "nosniff"
            assert headers["Cache-Control"] == "private, no-store"
            assert headers["Content-Disposition"] == 'inline; filename="manifest.json"'
            assert (
                request(BASE + "manifest.json", {"Cookie": "valid=1"}, "PUT")[0]
                == METHOD_NOT_ALLOWED_STATUS
            )
        finally:
            server.shutdown()
            server.server_close()
            worker.join()


class Integrity(unittest.TestCase):
    """Verify lazy readers check manifests and file content."""

    def test_reader_checks_manifest_and_file(self) -> None:
        import json

        file = b'{"safe":true}'
        doc = {
            "format": "socrat-evidence-v2",
            "event_key": "a" * 64,
            "artifacts": [
                {
                    "id": "E001",
                    "name": "safe.json",
                    "stored_chars": len(file),
                    "sha256": hashlib.sha256(file).hexdigest(),
                }
            ],
        }
        manifest = json.dumps(doc).encode("ascii")
        digest = hashlib.sha256(manifest).hexdigest()
        prefix = "spi/v1/" + "a" * 64 + "/" + digest
        reader = object.__new__(g.Reader)
        objects = {
            prefix + "/manifest.json": manifest,
            prefix + "/E001-safe.json": file,
        }
        reader.object = lambda key: objects[key]
        assert reader.read(prefix + "/E001-safe.json") == file
        assert reader.read(prefix + "/manifest.json") == manifest
        objects[prefix + "/E001-safe.json"] = b"changed"
        with pytest.raises(ValueError, match="artifact hash mismatch"):
            reader.read(prefix + "/E001-safe.json")
        with pytest.raises(ValueError, match="unlisted file"):
            reader.read(prefix + "/E002-other.json")
        objects[prefix + "/manifest.json"] = b"{}"
        with pytest.raises(ValueError, match=r"manifest (?:hash|identity) mismatch"):
            reader.read(prefix + "/manifest.json")

    def test_redirect_denied(self) -> None:
        with pytest.raises(ValueError, match="redirect denied"):
            g.NoRedirect().redirect_request(None, None, 302, "", {}, "http://evil/")

    def test_trusted_auth_response(self) -> None:
        import os
        from unittest.mock import patch

        class Response:
            status: ClassVar[int] = 204

            def __init__(self) -> None:
                self.headers = {"X-authentik-groups": "homelab-owner|other"}

        class Connection:
            sent: ClassVar[dict[str, str] | None] = None

            def close(self) -> None:
                """No-op close while the auth call is mocked out."""

            def request(self, *_args: object, headers: dict[str, str] | None = None) -> None:
                assert headers is not None
                type(self).sent = headers

            def getresponse(self) -> Response:
                return response

        response = Response()
        with patch.dict(
            os.environ,
            {
                "AUTH_URL": g.ORIGIN + "/outpost.goauthentik.io/auth/nginx",
                "S3_ACCESS_KEY": "reader",
                "S3_SECRET_KEY": "private",
            },
        ):
            reader = g.Reader()
        with patch.object(g, "HTTPSConnection", lambda *_args, **_kwargs: Connection()):
            assert reader.authorized("session=valid")
            assert Connection.sent is not None
            assert Connection.sent["X-Original-URL"] == g.ORIGIN + "/spi/v1/"
            assert Connection.sent["Cookie"] == "session=valid"
            response = Response()
            response.headers = {"X-authentik-groups": "homelab-observer"}
            assert not reader.authorized("session=valid")
        assert not reader.authorized("")
        assert not reader.authorized("a\r\nX-authentik-groups: homelab-owner")

    def test_signing_against_openssl_canonical_vector(self) -> None:
        import subprocess

        def sha(data: bytes) -> str:
            return hashlib.sha256(data).hexdigest()

        def hmac_openssl(key: bytes, data: bytes) -> bytes:
            return subprocess.check_output(
                [
                    "openssl",
                    "dgst",
                    "-sha256",
                    "-mac",
                    "HMAC",
                    "-macopt",
                    "hexkey:" + key.hex(),
                    "-binary",
                ],
                input=data,
            )

        stamp = "20260102T030405Z"
        scope = "20260102/us-east-1/s3/aws4_request"
        canonical = (
            "GET\n/spi-evidence/%C3%A9%20a\n\nhost:rustfs:9000\nx-amz-content-sha256:"
            + sha(b"")
            + "\nx-amz-date:"
            + stamp
            + "\n\nhost;x-amz-content-sha256;x-amz-date\n"
            + sha(b"")
        )
        key = b"AWS4secret"
        for part in (b"20260102", b"us-east-1", b"s3", b"aws4_request"):
            key = hmac_openssl(key, part)
        expected = hmac_openssl(
            key,
            ("AWS4-HMAC-SHA256\n" + stamp + "\n" + scope + "\n" + sha(canonical.encode())).encode(),
        ).hex()
        actual = g.sign(
            "GET",
            "http://rustfs:9000/spi-evidence/é a",
            "AKID",
            "secret",
            now=datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC),
        )
        assert actual["Authorization"].endswith("Signature=" + expected)


class PreservedPreviewTests(unittest.TestCase):
    """Check preview always serves an allow-listed safe type."""

    def test_preview_type_allowlist(self) -> None:
        for name, mime in [
            ("E001-file.pdf", "application/pdf"),
            ("E001-file.png", "image/png"),
            ("E001-file.mp4", "video/mp4"),
        ]:
            assert g.presentation(name) == (mime, True)
        for name in [
            "E001-file.html",
            "E001-file.svg",
            "E001-file.js",
            "E001-file.unknown",
        ]:
            assert g.presentation(name) == ("application/octet-stream", False)
        for value in [
            "bytes=0-1,3-4",
            "bytes=-",
            "bytes=-0",
            "bytes=8-9",
            "bytes=2-1",
            "Bytes=0-1",
        ]:
            with pytest.raises(
                ValueError,
                match=r"invalid range|empty suffix|unsatisfiable range",
            ):
                g.byte_range(value, 8)
        assert g.byte_range("bytes=-2", 8) == (6, 7)
        assert g.byte_range("bytes=2-", 8) == (2, 7)

    def test_v3_binary_artifact_integrity(self) -> None:
        import json

        body = b"\x89PNG\r\n\x1a\n\xff\x00"
        doc = {
            "format": "socrat-evidence-v3",
            "event_key": "a" * 64,
            "artifacts": [
                {
                    "id": "E001",
                    "name": "image.png",
                    "stored_bytes": len(body),
                    "sha256": hashlib.sha256(body).hexdigest(),
                }
            ],
        }
        manifest = json.dumps(doc).encode("ascii")
        digest = hashlib.sha256(manifest).hexdigest()
        prefix = "spi/v1/" + "a" * 64 + "/" + digest
        reader = object.__new__(g.Reader)
        objects = {
            prefix + "/manifest.json": manifest,
            prefix + "/E001-image.png": body,
        }
        reader.object = lambda key: objects[key]
        assert reader.read(prefix + "/E001-image.png") == body
        objects[prefix + "/E001-image.png"] = b"corrupt"
        with pytest.raises(ValueError, match="artifact hash mismatch"):
            reader.read(prefix + "/E001-image.png")
