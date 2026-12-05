#!/usr/bin/env python3
"""Turn one native 3x-ui JSON subscription into a loopback Xray client."""

import json
import os
import ssl
import urllib.parse
import urllib.request
from pathlib import Path
from typing import cast, override

ENDPOINT = "91.189.82.238"
PORT = 32053
HTTP_OK = 200
MAX_BODY_BYTES = 262144


def _g(value: object) -> dict[str, object]:
    """Narrow one decoded JSON fragment to its mapping."""
    return cast("dict[str, object]", value)


def _vless_candidates(profiles: list[object]) -> list[object]:
    """Collect vless outbounds from every native profile in the subscription."""
    return [
        outbound
        for profile in profiles
        for outbound in cast("list[object]", _g(profile or {}).get("outbounds") or [])
        if _g(outbound).get("protocol") == "vless"
    ]


def _check_tls(item: object) -> None:
    """Reject any allowInsecure flag anywhere in the outbound tree."""
    if not isinstance(item, dict):
        return
    for key, nested in item.items():
        if key == "allowInsecure" and nested is not False:
            msg = "TLS_POLICY"
            raise RuntimeError(msg)
        _check_tls(nested)


def _inbound(door: str) -> dict[str, object]:
    """Build the loopback inbound for the optional dokodemo-door target."""
    if door:
        return {
            "tag": "door",
            "listen": "127.0.0.1",
            "port": 18443,
            "protocol": "dokodemo-door",
            "settings": {"address": door, "port": 443, "network": "tcp"},
        }
    return {
        "tag": "proxy",
        "listen": "127.0.0.1",
        "port": 18443,
        "protocol": "http",
    }


def _validate(outbound: dict[str, object]) -> None:
    """Enforce endpoint, streaming and TLS policy on the single candidate."""
    settings = cast("dict[str, object]", outbound.get("settings") or {})
    vnext = cast("list[object]", settings.get("vnext") or [settings])
    endpoint = cast("dict[str, object]", vnext[0])
    stream = cast("dict[str, object]", outbound.get("streamSettings") or {})
    if endpoint.get("address") != ENDPOINT or endpoint.get("port") != PORT:
        msg = "PROFILE_POLICY"
        raise RuntimeError(msg)
    if stream.get("security") != "reality":
        msg = "PROFILE_POLICY"
        raise RuntimeError(msg)
    reality = cast("dict[str, object]", stream.get("realitySettings") or {})
    if not isinstance(reality.get("publicKey"), str):
        msg = "REALITY_IDENTITY"
        raise TypeError(msg)


def prepare(value: object, door: str) -> dict[str, object]:
    """Build the reviewed loopback client config from one subscription."""
    profiles: list[object] = cast("list[object]", value) if isinstance(value, list) else [value]
    candidates = _vless_candidates(profiles)
    if len(candidates) != 1:
        msg = "PROFILE_COUNT"
        raise RuntimeError(msg)
    outbound = json.loads(json.dumps(candidates[0]))
    _validate(outbound)
    _check_tls(outbound)
    outbound["tag"] = "service-vpn"
    return {
        "log": {"loglevel": "none"},
        "inbounds": [_inbound(door)],
        "outbounds": [outbound],
    }


def main() -> None:
    """Fetch the subscription once and publish the reviewed client config."""
    raw = Path("/vpn-identity/subscription-url").read_text().strip()
    url = urllib.parse.urlparse(raw)
    if (
        url.scheme != "https"
        or url.hostname != "vpn.alchemmist.xyz"
        or url.port
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        msg = "SUBSCRIPTION_POLICY"
        raise RuntimeError(msg)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        @override
        def redirect_request(self, *_args: object, **_kwargs: object) -> None:
            """Refuse any redirect of the single reviewed subscription fetch."""
            msg = "SUBSCRIPTION_REDIRECT"
            raise RuntimeError(msg)

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        NoRedirect(),
    )
    request = urllib.request.Request(raw, headers={"User-Agent": "homelab-service-vpn"})
    with opener.open(request, timeout=8) as response:
        if response.status != HTTP_OK:
            msg = "SUBSCRIPTION_HTTP"
            raise RuntimeError(msg)
        body = response.read(MAX_BODY_BYTES + 1)
    if len(body) > MAX_BODY_BYTES:
        msg = "SUBSCRIPTION_SIZE"
        raise RuntimeError(msg)
    config = prepare(json.loads(body), os.environ.get("VPN_DOOR") or "")
    temporary = Path("/vpn-runtime/client.json.tmp")
    temporary.write_text(json.dumps(config))
    temporary.chmod(0o600)
    temporary.replace(Path("/vpn-runtime/client.json"))
    print("VPN_SUBSCRIPTION_PREPARED")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, TypeError) as err:
        print("VPN_SUBSCRIPTION_PREPARE_FAILED")
        raise SystemExit(1) from err
