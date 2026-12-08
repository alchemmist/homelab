"""Prepare the deeperseeker service VPN client config from its subscription.

The pinned subscription is fetched over TLS, validated against the fixed
endpoint, Reality and TLS policies, and written as a single readiness-swapped
client config; no unsafe TLS setting survives.
"""

import json
import os
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ENDPOINT = os.environ["VPN_ENDPOINT"]
PORT = int(os.environ["VPN_PORT"])
HTTP_OK = 200
SUBSCRIPTION_MAX_BYTES = 262144


def vless_outbounds(profiles: list[object]) -> list[dict[str, object]]:
    """Collect every VLESS outbound from the parsed service profiles."""
    outbounds: list[dict[str, object]] = []
    for profile in profiles:
        if isinstance(profile, dict):
            outbounds.extend(
                [item for item in profile.get("outbounds") or [] if item.get("protocol") == "vless"]
            )
    return outbounds


def reject_unsafe_tls(node: object) -> None:
    """Reject any insecure TLS setting (e.g. allowInsecure) in the config."""
    if isinstance(node, dict):
        for key, item in node.items():
            if key == "allowInsecure" and item is not False:
                msg = "TLS_POLICY"
                raise SystemExit(msg)
            reject_unsafe_tls(item)
    elif isinstance(node, list):
        for item in node:
            reject_unsafe_tls(item)


def validate_profile(outbound: dict[str, object]) -> None:
    """Enforce the pinned endpoint and Reality policy on one outbound."""
    settings_value = outbound.get("settings")
    settings = settings_value if isinstance(settings_value, dict) else {}
    endpoint = (settings.get("vnext") or [{}])[0] or settings
    stream_value = outbound.get("streamSettings")
    stream = stream_value if isinstance(stream_value, dict) else {}
    if (
        endpoint.get("address") != ENDPOINT
        or endpoint.get("port") != PORT
        or stream.get("security") != "reality"
    ):
        msg = "PROFILE_POLICY"
        raise SystemExit(msg)
    reject_unsafe_tls(outbound)
    if not isinstance((stream.get("realitySettings") or {}).get("publicKey"), str):
        msg = "REALITY_IDENTITY"
        raise SystemExit(msg)


def prepare(value: object) -> dict[str, object]:
    """Build the client config from the single reviewed VLESS outbound."""
    profiles = value if isinstance(value, list) else [value]
    outbounds = vless_outbounds(profiles)
    if len(outbounds) != 1:
        msg = "PROFILE_COUNT"
        raise SystemExit(msg)
    outbound = json.loads(json.dumps(outbounds[0]))
    validate_profile(outbound)
    outbound["tag"] = "service-vpn"
    return {
        "log": {"loglevel": "none"},
        "inbounds": [
            {
                "tag": "browser-socks",
                "listen": "127.0.0.1",
                "port": 1080,
                "protocol": "socks",
                "settings": {"udp": False, "auth": "noauth"},
            }
        ],
        "outbounds": [outbound],
    }


def main() -> None:
    """Fetch, validate and install the service VPN client config once."""
    with Path("/vpn-identity/subscription-url").open(encoding="utf8") as identity:
        raw = identity.read().strip()
    url = urlparse(raw)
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
        raise SystemExit(msg)
    req = urllib.request.Request(raw, method="GET")
    with urllib.request.urlopen(req, timeout=8) as response:
        if response.status != HTTP_OK:
            msg = "SUBSCRIPTION_HTTP"
            raise SystemExit(msg)
        body = response.read(SUBSCRIPTION_MAX_BYTES + 1)
    if len(body) > SUBSCRIPTION_MAX_BYTES:
        msg = "SUBSCRIPTION_SIZE"
        raise SystemExit(msg)
    config = prepare(json.loads(body.decode()))
    tmp = "/vpn-runtime/client.json.tmp"
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(config, handle)
    Path(tmp).rename("/vpn-runtime/client.json")
    print("VPN_SUBSCRIPTION_PREPARED")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        print("VPN_SUBSCRIPTION_PREPARE_FAILED")
        raise
    except Exception as failure:
        print("VPN_SUBSCRIPTION_PREPARE_FAILED")
        raise SystemExit(1) from failure
