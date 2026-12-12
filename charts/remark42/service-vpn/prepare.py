#!/usr/bin/env python3
"""Turn one native 3x-ui JSON subscription into a loopback Xray client."""

import json
import os
import ssl
import urllib.parse
import urllib.request
from pathlib import Path
from typing import NoReturn, cast, override

ENDPOINT = "91.189.82.238"
PORT = 32053
HTTP_OK = 200
SUBSCRIPTION_MAX_BYTES = 262144


def _g(value: object) -> "dict[str, object]":
    """Narrow one subscription node to a mapping."""
    return cast("dict[str, object]", value)


def prepare(value: object, door: str) -> "dict[str, object]":
    """Reduce the fetched subscription to exactly one reviewed reality outbound.

    The nested walk folds every allowInsecure sighting into the single
    TLS_POLICY refusal, and the returned client never inherits foreign
    routing, listeners or logging from the profile.
    """
    profiles = cast("list[object]", value) if isinstance(value, list) else [value]
    candidates: list[dict[str, object]] = []
    for profile in profiles:
        candidates.extend(
            _g(outbound)
            for outbound in cast("list[object]", _g(profile).get("outbounds") or [])
            if _g(outbound).get("protocol") == "vless"
        )
    if len(candidates) != 1:
        msg = "PROFILE_COUNT"
        raise RuntimeError(msg)
    outbound = cast("dict[str, object]", json.loads(json.dumps(candidates[0])))
    settings = _g(outbound.get("settings") or {})
    endpoint = _g(cast("list[object]", settings.get("vnext") or [settings])[0])
    stream = _g(outbound.get("streamSettings") or {})
    if endpoint.get("address") != ENDPOINT or endpoint.get("port") != PORT:
        msg = "PROFILE_POLICY"
        raise RuntimeError(msg)
    if stream.get("security") != "reality":
        msg = "PROFILE_POLICY"
        raise RuntimeError(msg)
    if not isinstance(_g(stream.get("realitySettings") or {}).get("publicKey"), str):
        msg = "REALITY_IDENTITY"
        raise RuntimeError(msg)

    def check(item: object) -> None:
        if not isinstance(item, dict):
            return
        for key, nested in cast("dict[str, object]", item).items():
            if key == "allowInsecure" and nested is not False:
                msg = "TLS_POLICY"
                raise RuntimeError(msg)
            check(nested)

    check(outbound)
    outbound["tag"] = "service-vpn"
    if door:
        inbound = {
            "tag": "door",
            "listen": "127.0.0.1",
            "port": 18443,
            "protocol": "dokodemo-door",
            "settings": {"address": door, "port": 443, "network": "tcp"},
        }
    else:
        inbound = {
            "tag": "proxy",
            "listen": "127.0.0.1",
            "port": 18443,
            "protocol": "http",
        }
    return {"log": {"loglevel": "none"}, "inbounds": [inbound], "outbounds": [outbound]}


def main() -> None:
    """Fetch the one reviewed subscription URL and atomically install the client."""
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
        def redirect_request(self, *_args: object, **_kwargs: object) -> NoReturn:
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
        body = response.read(SUBSCRIPTION_MAX_BYTES + 1)
    if len(body) > SUBSCRIPTION_MAX_BYTES:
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
    except Exception:
        print("VPN_SUBSCRIPTION_PREPARE_FAILED")
        raise SystemExit(1) from None
