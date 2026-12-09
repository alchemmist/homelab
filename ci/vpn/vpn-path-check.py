#!/usr/bin/env python3
"""One bounded unauthenticated HTTPS check. No retries, proxy changes or tunnel claims.

Run manually from approved Russian fixed/mobile and external vantage points.
Use public URLs only: NEVER supply subscription, share, API or credential URLs.
"""

import argparse
import datetime
import hashlib
import http.client
import json
import socket
import ssl
import time
import urllib.parse

ALLOWED_HOSTS = {
    "wiki.socrat.alchemmist.xyz",
    "grafana.socrat.alchemmist.xyz",
    "vpn.alchemmist.xyz",
}
CONTROL_ADDRESSES = ("109.120.141.60", "109.173.40.247")
MAX_BYTES = 2 * 1024 * 1024
FAMILY_IPV4 = 4
MIN_USEFUL_BYTES = 32768
HTTP_OK = 200


def endpoint(url: str) -> urllib.parse.SplitResult:
    """Validate the URL shape against the approved public HTTPS allowlist."""
    parsed: urllib.parse.SplitResult = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in ALLOWED_HOSTS
        or parsed.port not in (None, 443)
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or any(c in url for c in ("\r", "\n", "\x00"))
    ):
        msg = "Only approved public HTTPS endpoints on 443 without credentials/query/fragment"
        raise ValueError(msg)
    if parsed.hostname == "vpn.alchemmist.xyz" and parsed.path not in ("", "/"):
        msg = "VPN subscription/panel paths must not be used as diagnostic inputs"
        raise ValueError(msg)
    return parsed


def check(
    url: str, vantage: str, family: int = FAMILY_IPV4, control_address: str | None = None
) -> dict[str, object]:
    """One bounded unauthenticated HTTPS probe from the given vantage point.

    Errors are reported by type only; no raw response, URL or
    credentials are recorded.
    """
    parsed = endpoint(url)
    host = parsed.hostname
    if host is None:
        reason = "Approved hostname required"
        raise ValueError(reason)
    if control_address is not None and (
        control_address not in CONTROL_ADDRESSES or family != FAMILY_IPV4
    ):
        msg = "Explicit controls are limited to the two approved IPv4 ingress addresses"
        raise ValueError(msg)
    result = {
        "utc": datetime.datetime.now(datetime.UTC).isoformat(),
        "vantage_label": vantage,
        "family": family,
        "host": host,
        "path_sha256": hashlib.sha256((parsed.path or "/").encode()).hexdigest(),
        "native_tunnel_test": False,
        "automatic_recovery": False,
        "minimum_useful_transfer_bytes": MIN_USEFUL_BYTES,
    }
    stage: str | None = "dns"
    start = time.monotonic()
    try:
        address = socket.getaddrinfo(
            host,
            443,
            socket.AF_INET if family == FAMILY_IPV4 else socket.AF_INET6,
            socket.SOCK_STREAM,
        )[0]
        result["dns_address"] = address[4][0]
        if control_address is not None:
            address = (*address[:4], (control_address, 443))
        result["explicit_control_address"] = control_address is not None
        result["address"] = address[4][0]
        stage = "tcp"
        with socket.socket(address[0], socket.SOCK_STREAM) as raw:
            raw.settimeout(12)
            raw.connect(address[4])
            result["tcp_connected"] = True
            stage = "tls"
            context = ssl.create_default_context()
            context.set_alpn_protocols(["http/1.1"])
            with context.wrap_socket(raw, server_hostname=host) as tls:
                result.update(
                    tls_verified=True,
                    tls_version=tls.version(),
                    alpn=tls.selected_alpn_protocol(),
                )
                stage = "https_transfer"
                request = (
                    "GET "
                    + (parsed.path or "/")
                    + " HTTP/1.1\r\nHost: "
                    + host
                    + "\r\nConnection: close\r\nUser-Agent: homelab-bounded-path-check/1\r\n\r\n"
                )
                tls.sendall(request.encode("ascii"))
                with http.client.HTTPResponse(tls) as response:
                    response.begin()
                    result["http_status"] = response.status
                    try:
                        data = response.read(MAX_BYTES + 1)
                    except http.client.IncompleteRead as error:
                        result.update(received_bytes=len(error.partial), complete=False)
                        raise
                    result["received_bytes"] = len(data)
                    result["complete"] = len(data) <= MAX_BYTES and response.length in (
                        None,
                        0,
                    )
                    result["complete_success_above_32k"] = bool(
                        result["complete"]
                        and len(data) > MIN_USEFUL_BYTES
                        and response.status == HTTP_OK
                    )
        reached_http_ok = result.get("complete") and result.get("http_status") == HTTP_OK
        stage = None if reached_http_ok else "https_transfer"
    except (OSError, ValueError, http.client.HTTPException) as error:
        result["error_type"] = type(error).__name__
    result["first_failed_stage"] = stage
    result["elapsed_seconds"] = round(time.monotonic() - start, 3)
    return result


def main() -> None:
    """Run one bounded probe and print its machine-readable result."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="https://wiki.socrat.alchemmist.xyz/")
    parser.add_argument(
        "--vantage",
        required=True,
        help="Non-sensitive ISP/ASN/network label, not a person identifier",
    )
    parser.add_argument("--family", type=int, choices=(4, 6), default=4)
    parser.add_argument(
        "--address",
        choices=CONTROL_ADDRESSES,
        help="Per-connection ingress control; no OS DNS/route override",
    )
    args = parser.parse_args()
    print(json.dumps(check(args.url, args.vantage, args.family, args.address), sort_keys=True))


if __name__ == "__main__":
    main()
