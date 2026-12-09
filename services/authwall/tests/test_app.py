"""Offline checks for the authwall wallpaper app.

The app package is importable only inside the authwall runtime (its PYTHONPATH
points at the service src), so this suite loads the server module from its
source file under the real dotted name. `patch("authwall.server.
groups_from_authentik")` keeps working because the loader registers that exact
module name in sys.modules. HTTP calls go through http.client, which never
follows redirects and keeps the audited URL surface explicit.
"""

from __future__ import annotations

import http.client
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast, override
from unittest.mock import patch

from PIL import Image

if TYPE_CHECKING:
    from collections.abc import Callable
    from http.client import HTTPMessage

    class DbLike(Protocol):
        """Store surface the assertions read."""

        def get(self, wallpaper_id: str) -> dict[str, object] | None:
            """Return the wallpaper row, if that id is stored."""
            ...

    class AppLike(Protocol):
        """App surface exercised by the offline tests."""

        db: DbLike

        def optimize(self, wallpaper_id: str) -> None:
            """Derive the stored derivatives for one uploaded wallpaper."""
            ...

    class ServerModule(Protocol):
        """Typed view of the runtime-loaded authwall server module."""

        App: type[AppLike]
        make_handler: Callable[[AppLike], type[BaseHTTPRequestHandler]]


SERVER_PATH = Path(__file__).resolve().parents[1] / "src" / "authwall" / "server.py"
OK_STATUS = 200
REDIRECT_STATUS = 302
UNAUTHORIZED_STATUS = 401


def load_server() -> ServerModule:
    """Import the authwall server module under its real dotted name."""
    loader = importlib.machinery.SourceFileLoader("authwall.server", str(SERVER_PATH))
    spec = importlib.util.spec_from_loader("authwall.server", loader)
    if spec is None or spec.loader is None:
        msg = "cannot load the authwall server module from the service source tree"
        raise RuntimeError(msg)
    module = importlib.util.module_from_spec(spec)
    sys.modules["authwall.server"] = module
    loader.exec_module(module)
    return cast("ServerModule", module)


def png() -> bytes:
    """Render one small in-memory PNG for upload bodies."""
    buf = io.BytesIO()
    Image.new("RGB", (32, 24), (20, 80, 40)).save(buf, format="PNG")
    return buf.getvalue()


SERVER = load_server()


class WallpaperTests(unittest.TestCase):
    """Drive the wallpaper app end to end over its local HTTP surface."""

    app: AppLike
    httpd: ThreadingHTTPServer
    thread: threading.Thread

    @override
    def setUp(self) -> None:
        """Start one app instance and its threaded HTTP server."""
        os.environ.pop("N8N_WEBHOOK_URL", None)
        os.environ.pop("RUSTFS_ENDPOINT", None)
        os.environ["WALLPAPER_AUTH"] = "off"
        scratch = Path(tempfile.gettempdir())
        os.environ["WALLPAPER_SQLITE"] = str(scratch / f"authwall-{uuid.uuid4().hex}.sqlite")
        os.environ["WALLPAPER_DIR"] = str(scratch / f"authwall-files-{threading.get_ident()}")
        self.app = SERVER.App()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), SERVER.make_handler(self.app))
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    @override
    def tearDown(self) -> None:
        """Stop the per-test HTTP server."""
        self.httpd.shutdown()

    def fetch(
        self,
        path: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, HTTPMessage, bytes]:
        """Perform one blocking HTTP round trip against the per-test server."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        status = response.status
        message = response.headers
        payload = response.read()
        conn.close()
        return status, message, payload

    def test_upload_optimize_toggle_and_scene(self) -> None:
        """Upload, optimize and activate one wallpaper, then render the scene."""
        boundary = "bound"
        body = (
            (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="file"; filename="lake.png"\r\n'
                "Content-Type: image/png\r\n\r\n"
            ).encode()
            + png()
            + f"\r\n--{boundary}--\r\n".encode()
        )
        status, _, payload = self.fetch(
            "/wallpapers/api/upload",
            method="POST",
            body=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        assert status == HTTPStatus.ACCEPTED
        ids = cast("list[str]", cast("dict[str, object]", json.loads(payload))["ids"])
        wallpaper_id = ids[0]
        self.app.optimize(wallpaper_id)
        row = self.app.db.get(wallpaper_id)
        assert row is not None
        assert row["status"] == "ready"
        status, _, _ = self.fetch(
            f"/wallpapers/api/items/{wallpaper_id}/active",
            method="POST",
            body=b'{"active": true}',
            headers={"Content-Type": "application/json"},
        )
        assert status == OK_STATUS
        _, _, css_bytes = self.fetch("/wallpapers/scene.css?seed=login")
        css = css_bytes.decode()
        assert wallpaper_id in css
        assert "data:image/webp;base64," in css
        _, _, full = self.fetch(f"/wallpapers/media/{wallpaper_id}.webp")
        assert full.startswith(b"RIFF")

    def test_gallery_delegation(self) -> None:
        """The items API answers by Authentik group membership."""
        delegation: list[tuple[str, int]] = [
            ("app-authwall-manager", 200),
            ("homelab-owner", 200),
            ("homelab-observer", 403),
        ]
        for group, expected in delegation:
            with (
                self.subTest(group=group),
                patch("authwall.server.groups_from_authentik", return_value={group}),
            ):
                status, _, _ = self.fetch("/wallpapers/api/items")
                assert status == expected

    def test_gallery_requires_owner_group(self) -> None:
        """Anonymous visitors may read the scene but never the gallery or API."""
        os.environ["WALLPAPER_AUTH"] = "on"
        status, headers, _ = self.fetch("/wallpapers/")
        assert status == REDIRECT_STATUS
        assert "if/flow/default-authentication-flow" in headers["Location"]
        _, _, css = self.fetch("/wallpapers/scene.css")
        assert b"body::before" in css
        status, _, _ = self.fetch("/wallpapers/api/items")
        assert status == UNAUTHORIZED_STATUS
        os.environ["WALLPAPER_AUTH"] = "off"


if __name__ == "__main__":
    unittest.main()
