"""Closed canonical RustFS fixture. The forward-auth self-call needs local trusted TLS."""

from typing import cast

from services.public_entry.evidence_alias import CANONICAL, render


def extend(graph: "dict[str, object]", catalog: "dict[str, object]") -> "dict[str, object]":
    """Append a fixed graph to the private compiled bundle, not a generic middleware translator.

    render(catalog) requires the complete pinned RustFS owner and
    the shared alias/SAN ownership.
    """
    render(catalog)
    http = cast("dict[str, object]", graph["http"])
    host = CANONICAL
    names = {
        "console": ("/", 100, "rustfs-console-http", 80),
        "outpost": ("/outpost.goauthentik.io/", 200, "authentik-server", 80),
        "evidence": ("/spi/v1/", 150, "rustfs-gateway", 8080),
        "public": ("/public/", 155, "rustfs-public-reader", 80),
    }
    existing_routers = cast("dict[str, object]", http["routers"])
    if "middlewares" in http or any(
        host in str(cast("dict[str, object]", r)["rule"]) for r in existing_routers.values()
    ):
        msg = "conflicting RustFS owner"
        raise ValueError(msg)
    routers: dict[str, object] = {}
    services: dict[str, object] = {}
    auth = "rustfs-local-auth"
    for key, (path, priority, svc, port) in names.items():
        name = "rustfs-canonical-" + key
        if name in existing_routers or name in cast("dict[str, object]", http["services"]):
            msg = "conflicting RustFS owner"
            raise ValueError(msg)
        routers[name] = {
            "entryPoints": ["websecure"],
            "rule": f"Host(`{host}`) && PathPrefix(`{path}`)",
            "priority": priority,
            "service": name,
            "tls": {},
        }
        if key == "console":
            cast("dict[str, object]", routers[name])["middlewares"] = [auth + "@file"]
        services[name] = {
            "loadBalancer": {
                "passHostHeader": True,
                "servers": [{"url": f"http://{svc}.identity.svc.cluster.local:{port}"}],
            }
        }
    return {
        "http": {
            **http,
            "routers": {**existing_routers, **routers},
            "services": {**cast("dict[str, object]", http["services"]), **services},
            "middlewares": {
                auth: {
                    "forwardAuth": {
                        "address": f"https://{host}/outpost.goauthentik.io/auth/traefik",
                        "trustForwardHeader": False,
                        "tls": {"ca": "/fixture/tls.crt"},
                    }
                }
            },
        }
    }
