"""Pin the public VPN HTTP-01 exception separately from TLS passthrough."""

import re
from typing import cast

import yaml

from ci.quality.charts import argocd_targets, render


def test_vpn_solver_route() -> None:
    """Check the mounted file-provider graph, not a standalone chart default."""
    target = next(t for t in argocd_targets()[0] if t["release"] == "traefik-moscow")
    docs = render(target)
    assert docs is not None
    config = next(
        doc
        for doc in docs
        if cast("dict[str, object]", doc["metadata"])["name"] == "moscow-local-sni"
    )
    graph = yaml.safe_load(cast("dict[str, str]", config["data"])["monori.yaml"])
    http = graph["http"]
    host = "vpn.alchemmist.xyz"
    pattern = r"^/[.]well-known/acme-challenge/[A-Za-z0-9_-]{43}$"
    assert http["routers"]["vpn-http01"] == {
        "rule": f"Host(`{host}`) && PathRegexp(`{pattern}`) && Method(`GET`)",
        "entryPoints": ["web"],
        "priority": 100,
        "service": "vpn-http01",
    }
    assert http["services"]["vpn-http01"] == {
        "loadBalancer": {"passHostHeader": True, "servers": [{"url": "http://10.250.0.2:80"}]}
    }
    assert {name for name, router in http["routers"].items() if host in router["rule"]} == {
        "vpn-http01"
    }
    assert graph["tcp"]["routers"]["vpn-sni"] == {
        "rule": f"HostSNI(`{host}`)",
        "entryPoints": ["sharedweb"],
        "tls": {"passthrough": True},
        "service": "private-vpn",
    }
    path = "/.well-known/acme-challenge/" + "a" * 40 + "1_-"
    assert re.fullmatch(pattern, path)
    for invalid in (
        "/",
        "/subscriptions",
        path[:-1],
        path + "a",
        path + "/child",
        path.replace(".", "x"),
    ):
        assert not re.fullmatch(pattern, invalid)
