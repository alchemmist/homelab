#!/usr/bin/env python3
"""One bounded credential-free probe per owned HTTPS entrance; never change DNS.

Forced entry IP preserves Host/SNI/certificate verification. This is NOT ordinary
DNS/failover proof. Self/public hairpin checks are explicitly local-only evidence.
"""

import argparse
import http.client
import json
import socket
import ssl
import time
import urllib.parse
from http import HTTPStatus
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

HOST = "auth.socrat.alchemmist.xyz"
PATH = "/application/o/rancher/.well-known/openid-configuration"
ISSUER = "https://" + HOST + "/application/o/rancher/"
MAX_DISCOVERY_BYTES = 65_536
ENTRIES = {
    "home": "109.173.40.247",
    "vps": "109.120.141.60",
    "internal": "192.168.0.250",
}
VANTAGES = ["home", "vps", "workstation", "external"]
DISCOVERY_ENDPOINT_KEYS = ["authorization_endpoint", "token_endpoint", "jwks_uri"]


def https_endpoint_url(data: "Mapping[str, object]", key: str) -> bool:
    """Check that one discovery endpoint is an https URL on the reviewed host only."""
    value = data.get(key)
    if not isinstance(value, str):
        return False
    try:
        url = urllib.parse.urlsplit(value)
    except ValueError:
        return False
    return (
        url.scheme == "https"
        and url.hostname == HOST
        and not url.username
        and not url.password
        and url.port in (None, 443)
    )


def valid_discovery(data: object) -> bool:
    """Accept only the reviewed issuer and same-host https discovery endpoints."""
    if not isinstance(data, dict) or data.get("issuer") != ISSUER:
        return False
    return all(https_endpoint_url(data, key) for key in DISCOVERY_ENDPOINT_KEYS)


CLASSIFICATIONS: "Sequence[tuple[tuple[type[BaseException], ...], str]]" = [
    ((ssl.SSLCertVerificationError,), "tls_certificate"),
    ((ssl.SSLError,), "tls_error"),
    ((TimeoutError,), "timeout"),
    ((ConnectionRefusedError,), "connection_refused"),
    ((ValueError, TypeError), "invalid_json_or_schema"),
    ((OSError, http.client.HTTPException), "transport_or_http_error"),
]


def classify_failure(error: BaseException) -> "str | None":
    """Map an expected transport, TLS or JSON failure to its failure kind."""
    for exception_types, kind in CLASSIFICATIONS:
        if isinstance(error, exception_types):
            return kind
    return None


def attempt_probe(
    entry: str,
    result: "dict[str, object]",
    timeout: float,
    phase: "dict[str, object]",
) -> None:
    """Drive one forced-IP probe attempt, updating result through phase states."""
    raw = None
    tls = None
    response = None
    try:
        raw = socket.create_connection((ENTRIES[entry], 443), timeout=timeout)
        result["tcp_ok"] = True
        phase["at"] = "tls"
        tls = ssl.create_default_context().wrap_socket(raw, server_hostname=HOST)
        result["tls_ok"] = True
        phase["at"] = "http"
        tls.sendall(
            (
                "GET "
                + PATH
                + " HTTP/1.1\r\nHost: "
                + HOST
                + "\r\nConnection: close\r\nAccept: application/json\r\n\r\n"
            ).encode()
        )
        response = http.client.HTTPResponse(tls)
        response.begin()
        result["http_status"] = response.status
        result["http_ok"] = response.status == HTTPStatus.OK
        phase["at"] = "body"
        body = response.read(MAX_DISCOVERY_BYTES + 1)
        result["body_bytes"] = len(body)
        if len(body) > MAX_DISCOVERY_BYTES:
            result["failure_kind"] = "body_bound"
        elif not result["http_ok"]:
            result["failure_kind"] = "http_status"
        else:
            phase["at"] = "backend_schema"
            result["backend_ok"] = valid_discovery(json.loads(body))
            if not result["backend_ok"]:
                result["failure_kind"] = "unexpected_discovery"
    finally:
        if response is not None:
            response.close()
        if tls is not None:
            tls.close()
        elif raw is not None:
            raw.close()


def require_known_pair(entry: str, vantage: str) -> None:
    """Fail on unowned entries or vantages, keeping the LAN probe home-only."""
    if entry not in ENTRIES or vantage not in VANTAGES:
        msg = "Unknown owned entry or vantage"
        raise ValueError(msg)
    if entry == "internal" and vantage != "home":
        msg = "Private LAN probe is home-only"
        raise ValueError(msg)


def probe(entry: str, vantage: str, timeout: float = 3) -> "dict[str, object]":
    """Probe one owned entrance from one reviewed vantage."""
    require_known_pair(entry, vantage)
    started = time.monotonic()
    result = {
        "entry": entry,
        "vantage": vantage,
        "checked_at": int(time.time()),
        "tcp_ok": False,
        "tls_ok": False,
        "http_ok": False,
        "backend_ok": False,
        "local_only": vantage == "workstation" or entry in {"internal", vantage},
        "evidence": "forced-ip-host-sni; not normal DNS or client-failover acceptance",
    }
    phase: dict[str, object] = {"at": "tcp"}
    try:
        attempt_probe(entry, result, timeout, phase)
    except Exception as error:
        failure_kind = classify_failure(error)
        if failure_kind is None:
            raise
        result["failure_kind"] = failure_kind
    if not result["backend_ok"]:
        result["failure_phase"] = phase["at"]
    result["duration_ms"] = round((time.monotonic() - started) * 1000)
    return result


def main() -> None:
    """Parse arguments and print the credential-free entrance report."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--vantage", required=True, choices=["home", "vps", "workstation", "external"])
    p.add_argument("--entry", action="append", choices=ENTRIES)
    args = p.parse_args()
    entries = args.entry or (
        ["home", "vps", "internal"] if args.vantage == "home" else ["home", "vps"]
    )
    results = [probe(str(entry), str(args.vantage)) for entry in dict.fromkeys(entries)]
    print(
        json.dumps(
            {"writes": False, "credentials_used": False, "results": results},
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
