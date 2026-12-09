#!/usr/bin/env python3
"""Anonymous negative probes only, forced public entrances with ordinary TLS validation."""

import argparse
import ast
import concurrent.futures
import ipaddress
import json
import subprocess
import urllib.parse
from http import HTTPStatus
from pathlib import Path
from typing import cast


def addresses(explicit: list[str] | None = None) -> list[str]:
    """Perform the addresses operation.

    Without an explicit inventory, the existing migration-owned
    public address inventory is reused.
    """
    if explicit:
        values = explicit
    else:
        source = Path(__file__).with_name("check-public-ingress.py")
        tree = ast.parse(source.read_text())
        values = next(
            ast.literal_eval(n.value)
            for n in tree.body
            if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "ADDRESSES" for t in n.targets)
        )
    entrance_count = 2
    if (
        len(values) != entrance_count
        or len(set(values)) != entrance_count
        or any(
            not isinstance(address, ipaddress.IPv4Address) or not address.is_global
            for address in map(ipaddress.ip_address, values)
        )
    ):
        msg = "Exactly two distinct public IPv4 entrances required"
        raise ValueError(msg)
    return values


def probe(case: tuple[object, ...]) -> dict[str, object]:
    """Perform the probe operation."""
    host = cast("str", case[0])
    ip = cast("str", case[1])
    path = cast("str", case[2])
    expected = case[3]
    options = case[4:]
    method = cast("str", options[0]) if options else "GET"
    auth = cast("str | None", options[1]) if len(options) > 1 else "Bearer intentionally-invalid"
    args = [
        "curl",
        "-sS",
        "--max-time",
        "12",
        "--path-as-is",
        "--resolve",
        f"{host}:443:{ip}",
        "-H",
        "X-authentik-username: admin",
        "-H",
        "X-authentik-groups: homelab-owner",
        "-H",
        "X-Forwarded-For: 10.250.0.4",
        "-H",
        "X-Forwarded-Host: evil.invalid",
        "-H",
        "X-Forwarded-Proto: http",
        "-D",
        "-",
        "-o",
        "/dev/null",
        f"https://{host}{path}",
    ]
    if auth:
        args[1:1] = ["--header", "Authorization: " + auth]
    if method != "GET":
        args[1:1] = [
            "--request",
            method,
            "--header",
            "Content-Type: application/json",
            "--data",
            "{}",
        ]
    p = subprocess.run(args, text=True, capture_output=True, timeout=15, check=False)
    statuses = [line.split()[1] for line in p.stdout.splitlines() if line.startswith("HTTP/")]
    status = int(statuses[-1]) if statuses else 0
    location = next(
        (
            line.split(":", 1)[1].strip()
            for line in p.stdout.splitlines()
            if line.lower().startswith("location:")
        ),
        "",
    )
    u = urllib.parse.urlsplit(location)
    good = p.returncode == 0 and (
        status in expected if isinstance(expected, (tuple, list)) else status == expected
    )
    if expected == HTTPStatus.FOUND:
        if host == "grafana.socrat.alchemmist.xyz":
            good &= (
                u.scheme in ("", "https")
                and u.hostname in (None, host)
                and u.path in ("/login", "/login/generic_oauth")
            )
        elif host == "status.alchemmist.xyz":
            good &= (
                u.scheme == "https"
                and u.hostname == "kuma.socrat.alchemmist.xyz"
                and u.path == urllib.parse.urlsplit(path).path
            )
        else:
            good &= (
                u.scheme == "https"
                and u.hostname == host
                and u.path == "/outpost.goauthentik.io/start"
            )
    return {
        "host": host,
        "entrance": ip,
        "path": path,
        "method": method,
        "status": status,
        "tls_verified": p.returncode == 0,
        "passed": bool(good),
    }


def main() -> None:
    """Run the command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--address",
        action="append",
        help="Repeat twice when running outside the repository",
    )
    ips = addresses(parser.parse_args().address)
    cases: list[tuple[object, ...]] = [
        (host, ip, path, code, method, None)
        for ip in ips
        for host, path, code, method in [
            ("search.socrat.alchemmist.xyz", "/", 200, "GET"),
            ("llm.socrat.alchemmist.xyz", "/", 200, "GET"),
            ("llm.socrat.alchemmist.xyz", "/api/v1/auths/", 401, "GET"),
            ("litellm.socrat.alchemmist.xyz", "/v1/models", (401, 403), "GET"),
            ("n8n.socrat.alchemmist.xyz", "/", 200, "GET"),
            ("n8n.socrat.alchemmist.xyz", "/rest/workflows", 401, "GET"),
            ("0.socrat.alchemmist.xyz", "/sync/rest/system/status", (401, 403), "GET"),
            ("1.socrat.alchemmist.xyz", "/sync/", 410, "GET"),
            ("kuma.socrat.alchemmist.xyz", "/dashboard", 200, "GET"),
            ("spi-evidence.socrat.alchemmist.xyz", "/", 200, "GET"),
            ("spi-evidence.socrat.alchemmist.xyz", "/bad", 404, "GET"),
            ("spi-evidence.socrat.alchemmist.xyz", "/bad", 405, "PUT"),
            ("spi-evidence.socrat.alchemmist.xyz", "/bad", 405, "DELETE"),
        ]
    ]
    cases += [
        ("grafana.socrat.alchemmist.xyz", ip, path, code, method, auth)
        for ip in ips
        for path, code, method, auth in [
            ("/", 302, "GET", None),
            ("/api/search", 401, "GET", None),
            ("/api/admin/settings", 401, "GET", None),
            ("/metrics", 404, "GET", None),
            ("/debug/pprof/", 404, "GET", None),
            ("/login", 403, "POST", None),
            ("/api/user", 403, "GET", "Basic aW52YWxpZDppbnZhbGlk"),
        ]
    ]
    cases += [
        ("rancher.socrat.alchemmist.xyz", ip, path, 401)
        for ip in ips
        for path in [
            "/v3/users",
            "/v3/clusters",
            "/v3/connect/register",
            "/v1/management.cattle.io.users",
        ]
    ]
    cases += [
        ("rancher.socrat.alchemmist.xyz", ip, path, 403, "POST")
        for ip in ips
        for path in [
            "/v3-public/localProviders/local?action=login",
            "//v3-public/localProviders/local?action=login",
        ]
    ]
    cases += [
        ("grafana-mcp.socrat.alchemmist.xyz", ip, path, code)
        for ip in ips
        for path, code in [("/mcp", 401), ("/metrics", 404), ("/healthz", 404)]
    ]
    cases += [
        ("status.alchemmist.xyz", ip, path, code)
        for ip in ips
        for path, code in [
            ("/status/socrat", 200),
            ("/api/status-page/socrat", 200),
            ("/api/status-page/heartbeat/socrat", 200),
            ("/socket.io/?EIO=4&transport=polling", 404),
            ("/socket.io/?EIO=4&transport=websocket", 404),
            ("/metrics", 404),
            ("/api/settings", 404),
            ("/api/push/intentionally-invalid?status=up", 404),
            ("/dashboard", 302),
            ("/settings", 302),
            ("/login", 302),
            ("/manage-status-page", 302),
        ]
    ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(probe, cases))
    failed = [r for r in results if not r["passed"]]
    print(
        json.dumps(
            {
                "checks": len(results),
                "passed": len(results) - len(failed),
                "failures": failed,
            },
            indent=2,
        )
    )
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
