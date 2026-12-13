"""Compile an alternative fixed-destination Moscow relay; no node/API transport.

The reserved VIP is fixed by moscow-owner-service.yaml; node DNS has no svc
zone.
"""

import argparse
import ipaddress
import json
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[2]
SERVICE = ROOT / "deploy/public-web/shared-candidate/moscow-owner-service.yaml"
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


def local_front() -> str:
    """Use the Service owner's reservation only for the reviewed node-local web path."""
    service = yaml.safe_load(SERVICE.read_text())
    spec = service["spec"]
    vip = spec["clusterIP"]
    network = ipaddress.IPv4Network("10.43.0.0/16")
    if (
        not isinstance(vip, str)
        or ipaddress.IPv4Address(vip) not in network
        or vip in {"10.43.0.0", "10.43.0.1", "10.43.0.10", "10.43.255.255"}
    ):
        msg = "Invalid local front Service VIP"
        raise ValueError(msg)
    if (
        service["apiVersion"] != "v1"
        or service["kind"] != "Service"
        or service["metadata"]["namespace"] != "traefik-moscow"
        or service["metadata"]["name"] != "moscow-local-front"
        or spec["type"] != "ClusterIP"
        or spec["internalTrafficPolicy"] != "Local"
        or spec["selector"] != {"app.kubernetes.io/name": "traefik-moscow"}
        or spec["ports"]
        != [
            {"name": "http", "port": 80, "targetPort": 8080, "protocol": "TCP"},
            {"name": "https", "port": 443, "targetPort": 10443, "protocol": "TCP"},
        ]
    ):
        msg = "Unexpected local front Service contract"
        raise ValueError(msg)
    return vip


def render(*, preview: bool) -> dict[str, object]:
    """Keep the old eight socket/protocol pairs; only web TCP changes destination."""
    front = local_front()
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
                    "rewriteAddress": front if local else expected,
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
