#!/usr/bin/env python3
"""Explicit isolated real S3 fixture gate; no incidents, publishing or root keys.

Never invoked by tests/deploy. Requires local operator port-forward and private
machine-only credentials JSON. Leaves fixture intentionally (no Delete grants).
"""

import argparse
import hashlib
import importlib.util
import json
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from xml.etree.ElementTree import Element

Request = Callable[[str, str, str, bytes], tuple[int, bytes]]

STATUS_OK = 200
STATUS_NOT_FOUND = 404
STATUS_FORBIDDEN = 403
HTTP_ERROR_BODY_BYTES = 16384
DENIAL_CODES = ("AccessDenied", "AllAccessDisabled")


def load(path: Path, name: str) -> ModuleType:
    """Execute load."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        msg = f"Cannot load {name}"
        raise ImportError(msg)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main() -> None:
    """Execute main."""
    p = argparse.ArgumentParser()
    p.add_argument("--machine-credentials", type=Path, required=True)
    p.add_argument("--apply-fixture", action="store_true")
    a = p.parse_args()
    root = Path(__file__).resolve().parents[2]
    b = load(Path(__file__).with_name("bootstrap.py"), "bootstrap")
    b.private_directory(a.machine_credentials.parent)
    b.private(a.machine_credentials)
    c = json.loads(a.machine_credentials.read_text())
    if set(c) != {"reader", "writer"} or c["reader"]["access"] == c["writer"]["access"]:
        msg = "separate machine-only credentials required, no root"
        raise ValueError(msg)
    g = load(root / "services/rustfs_gateway/gateway.py", "gateway")
    http = g.opener()
    if not a.apply_fixture:
        print("No requests: pass --apply-fixture only after foundation approval.")
        return
    from defusedxml import ElementTree as SafeXML

    origin = "http://127.0.0.1:19000"

    def request(role: str, method: str, path: str, payload: bytes = b"") -> tuple[int, bytes]:
        url = origin + path
        headers = g.sign(method, url, c[role]["access"], c[role]["secret"], payload=payload)
        req = urllib.request.Request(
            url,
            method=method,
            headers=headers,
            data=payload if method == "PUT" else None,
        )
        try:
            with http.open(req, timeout=15) as response:
                data = response.read(g.MAX_BYTES + 1)
                if len(data) > g.MAX_BYTES:
                    msg = "oversized response"
                    raise ValueError(msg)
                return response.status, data
        except urllib.error.HTTPError as error:
            try:
                return error.code, error.read(HTTP_ERROR_BODY_BYTES)
            finally:
                error.close()

    event = hashlib.sha256(b"RustFS foundation isolated fixture v1, not an incident").hexdigest()
    body = b'{"foundation_fixture":true,"incident":false}\n'
    manifest = json.dumps(
        {
            "format": "socrat-evidence-v2",
            "event_key": event,
            "artifacts": [
                {
                    "id": "E001",
                    "name": "fixture.json",
                    "stored_chars": len(body),
                    "sha256": hashlib.sha256(body).hexdigest(),
                }
            ],
        },
        sort_keys=True,
    ).encode("ascii")
    prefix = "/spi-evidence/spi/v1/" + event + "/" + hashlib.sha256(manifest).hexdigest() + "/"
    ensure_fixture(request, prefix, body, manifest)
    cases = [
        ("reader", "PUT", prefix + "E001-fixture.json"),
        ("reader", "DELETE", prefix + "E001-fixture.json"),
        ("writer", "DELETE", prefix + "E001-fixture.json"),
        ("reader", "GET", "/spi-evidence/not-spi/fixture"),
        ("writer", "PUT", "/spi-evidence/not-spi/fixture"),
        ("reader", "GET", "/spi-evidence/"),
        ("writer", "GET", "/rustfs/admin/v3/info"),
        ("reader", "GET", "/rustfs/admin/v3/info"),
    ]
    verify_denial_gates(request, cases, SafeXML.fromstring)
    first_line = (
        "S3 fixture byte checks and eight explicit denial gates passed. "
        "Human SSO/download gates remain separate."
    )
    print(first_line)
    print("Fixture browser path: " + prefix.removeprefix("/spi-evidence") + "manifest.json")


def ensure_fixture(request: Request, prefix: str, body: bytes, manifest: bytes) -> None:
    """Store the deterministic fixture pieces and verify reader-visible bytes."""
    for filename, content in (("E001-fixture.json", body), ("manifest.json", manifest)):
        path = prefix + filename
        status, old = request("writer", "GET", path, b"")
        if status == STATUS_OK:
            if old != content:
                msg = "existing deterministic fixture mismatch; no overwrite"
                raise ValueError(msg)
        elif status == STATUS_NOT_FOUND:
            if request("writer", "PUT", path, content)[0] != STATUS_OK:
                msg = "fixture PUT failed; inspect privately, no blind retry"
                raise ValueError(msg)
        else:
            msg = "cannot verify fixture absence; no PUT"
            raise ValueError(msg)
        status, received = request("reader", "GET", path, b"")
        if status != STATUS_OK or received != content:
            msg = "reader bytes mismatch"
            raise ValueError(msg)


def verify_denial_gates(
    request: Request, cases: list[tuple[str, str, str]], parse: Callable[[bytes], Element]
) -> None:
    """Require an explicit 403 denial for every negative IAM gate case.

    XML parsing runs with entity features disabled: no external
    fetch and no body logging.
    """
    for role, method, path in cases:
        status, data = request(role, method, path, b"")
        if status != STATUS_FORBIDDEN:
            msg = "negative IAM gate failed; require explicit deny, not 404 or transport failure"
            raise ValueError(msg)
        doc = parse(data)
        code = next((e.text for e in doc.iter() if e.tag.rsplit("}", 1)[-1] == "Code"), None)
        if code not in DENIAL_CODES:
            msg = "unexpected denial response"
            raise ValueError(msg)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, SyntaxError, ImportError, RuntimeError):
        msg = (
            "Runtime gate failed; no secret/response body printed. "
            "Inspect private state; do not activate SPI."
        )
        raise SystemExit(msg) from None
