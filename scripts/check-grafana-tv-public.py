#!/usr/bin/env python3
"""Focused public TV acceptance at both entrances; no user/admin credentials."""

import argparse
import hashlib
import json
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from urllib.parse import urlsplit

PUBLIC_TOKEN_LENGTH = 32
TV_HOST = "grafana.socrat.alchemmist.xyz"
ENTRANCE_IPS = ("109.173.40.247", "109.120.141.60")


def _require_shared_url(raw: str) -> tuple[str, str, str, str]:
    """Validate the fetched shared TV URL and return (url, path, query, token)."""
    url = json.loads(raw)["startURL"]
    u = urlsplit(url)
    if u.scheme != "https":
        msg = "Shared TV URL is not HTTPS"
        raise RuntimeError(msg)
    if u.hostname != TV_HOST:
        msg = "Shared TV URL points at an unreviewed host"
        raise RuntimeError(msg)
    if not u.path.startswith("/public-dashboards/"):
        msg = "Shared TV URL is not a public dashboard link"
        raise RuntimeError(msg)
    token = u.path.split("/")[2]
    if len(token) != PUBLIC_TOKEN_LENGTH:
        msg = "Shared TV token has an unreviewed length"
        raise RuntimeError(msg)
    if not all(c in "0123456789abcdef" for c in token):
        msg = "Shared TV token carries unexpected characters"
        raise RuntimeError(msg)
    return url, u.path, u.query, token


def _expected_inset_digest() -> str:
    """Return the reviewed digest of the served traffic-light inset asset."""
    inset = (
        Path(__file__).resolve().parents[1]
        / "deploy/platform/grafana/public-entry/files/traffic-light-inset.js"
    )
    return hashlib.sha256(inset.read_bytes()).hexdigest()


def _check_entrance(ip: str, tv_path: str, tv_query: str, token: str, expected_js: str) -> int:
    """Run every reviewed acceptance check against one entrance IP."""
    passed = 0

    def check(
        name: str,
        path: str,
        status: int,
        body: dict[str, object] | None = None,
        headers: Sequence[str] = (),
        predicate: Callable[[bytes], object] | None = None,
    ) -> None:
        nonlocal passed
        cmd = [
            "curl",
            "--silent",
            "--show-error",
            "--max-time",
            "25",
            "--resolve",
            f"{TV_HOST}:443:{ip}",
            f"https://{TV_HOST}{path}",
            "--write-out",
            "\n%{http_code}",
        ]
        if body is not None:
            cmd += [
                "-H",
                "Content-Type: application/json",
                "--data",
                json.dumps(body),
            ]
        for h in headers:
            cmd += ["-H", h]
        r = subprocess.run(cmd, capture_output=True, check=True)
        data, code = r.stdout.rsplit(b"\n", 1)
        if int(code) != status:
            msg = f"{ip}: {name} failed ({code.decode()}); URL/body intentionally not logged"
            raise RuntimeError(msg)
        if predicate is not None and not predicate(data):
            msg = f"{ip}: {name} failed ({code.decode()}); URL/body intentionally not logged"
            raise RuntimeError(msg)
        print(f"PASS {ip}: {name} ({status})")
        passed += 1

    check(
        "shared dashboard HTML",
        tv_path + "?" + tv_query,
        200,
        headers=["Accept: text/html"],
        predicate=lambda b: b"/_socrat/traffic-light-inset.js" in b,
    )
    check(
        "exact served TV presentation asset",
        "/_socrat/traffic-light-inset.js",
        200,
        predicate=lambda b: hashlib.sha256(b).hexdigest() == expected_js,
    )
    check(
        "only approved dashboard metadata",
        "/api/public/dashboards/" + token,
        200,
        predicate=lambda b: (
            json.loads(b)["dashboard"]["uid"] == "socrat-traffic-light"
            and not json.loads(b)["meta"].get("canEdit", False)
        ),
    )
    for name, path in [
        ("search", "/api/search"),
        ("admin settings", "/api/admin/settings"),
        ("ordinary dashboard API", "/api/dashboards/uid/socrat-traffic-light"),
    ]:
        check("anonymous " + name + " denied", path, 401)
    check("arbitrary datasource API denied", "/api/ds/query", 401, body={})
    check(
        "local password login blocked",
        "/login",
        403,
        body={"user": "invalid", "password": "invalid"},
    )
    check(
        "Basic auth blocked",
        "/api/search",
        403,
        headers=["Authorization: Basic aW52YWxpZDppbnZhbGlk"],
    )
    check("metrics not published", "/metrics", 404)
    check("normal dashboard still gated", "/d/socrat-traffic-light", 302)
    check(
        "unknown public share denied",
        "/api/public/dashboards/" + "0" * PUBLIC_TOKEN_LENGTH,
        404,
    )
    return passed


def main() -> None:
    """Run the command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--url-file",
        required=True,
        help="Private fetched fully-url.json; token is not logged",
    )
    args = parser.parse_args()
    _url, tv_path, tv_query, token = _require_shared_url(Path(args.url_file).read_text())
    expected_js = _expected_inset_digest()
    passed = 0
    for ip in ENTRANCE_IPS:
        passed += _check_entrance(ip, tv_path, tv_query, token, expected_js)
    print(
        json.dumps(
            {
                "passed": passed,
                "scope": "focused two-IP forced-routing, not independent external provider",
            }
        )
    )


if __name__ == "__main__":
    main()
