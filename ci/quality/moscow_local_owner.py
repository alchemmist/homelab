"""Compile an alternative fixed-destination Moscow relay; no node/API transport.

FRONT is fixed by moscow-owner-service.yaml; node DNS has no svc
zone.
"""

import argparse
import json
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[2]
FRONT = "10.43.83.244"
TCP = (80, 443, 32053, 32083, 32084)
UDP = (443, 32085, 32086)
PREVIEW = {
    80: 48080,
    443: 48443,
    32053: 42053,
    32083: 42083,
    32084: 42084,
    32085: 42085,
    32086: 42086,
}


def render(*, preview: bool) -> dict[str, object]:
    """Keep the old eight socket/protocol pairs; only web TCP changes destination."""
    transit_pair_count = 2
    old = json.loads((ROOT / "deploy/vpn-hardening/moscow-transit.json").read_text())
    inbounds = old["inbounds"]
    if not isinstance(inbounds, list) or len(inbounds) != transit_pair_count:
        msg = "moscow-transit.json must keep the fixed tcp/udp inbound pair"
        raise RuntimeError(msg)
    tcp, udp = cast("list[dict[str, object]]", inbounds)
    expected = "10.250.0.2"
    if cast("dict[str, object]", tcp["settings"])["rewriteAddress"] != expected:
        msg = "tcp inbound lost the fixed destination"
        raise RuntimeError(msg)
    if cast("dict[str, object]", udp["settings"])["rewriteAddress"] != expected:
        msg = "udp inbound lost the fixed destination"
        raise RuntimeError(msg)
    if tcp["port"] != ",".join(map(str, TCP)) or udp["port"] != ",".join(map(str, UDP)):
        msg = "tcp/udp inbound ports drifted from the fixed pairs"
        raise RuntimeError(msg)
    if old["outbounds"] != [
        {"tag": "fixed-destination", "protocol": "freedom", "sendThrough": "10.250.0.40"}
    ]:
        msg = "fixed-destination outbound drifted"
        raise RuntimeError(msg)
    ib = []
    web = []
    for proto, ports, model in [("tcp", TCP, tcp), ("udp", UDP, udp)]:
        for port in ports:
            local = proto == "tcp" and port in (80, 443)
            tag = f"{proto}-{port}"
            cfg: dict[str, object] = {
                **model,
                "tag": tag,
                "listen": "127.0.0.1" if preview else model["listen"],
                "port": PREVIEW[port] if preview else port,
                "settings": {
                    **cast("dict[str, object]", model["settings"]),
                    "rewriteAddress": FRONT if local else expected,
                    "rewritePort": port,
                },
            }
            ib.append(cfg)
            if local:
                web.append(tag)
    return {
        **old,
        "inbounds": ib,
        "outbounds": [*old["outbounds"], {"tag": "local-web", "protocol": "freedom"}],
        "routing": {"rules": [{"type": "field", "inboundTag": web, "outboundTag": "local-web"}]},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("preview", "live-candidate"))
    print(
        json.dumps(render(preview=parser.parse_args().mode == "preview"), sort_keys=True, indent=2)
    )
