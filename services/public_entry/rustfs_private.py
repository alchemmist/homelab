"""Closed canonical RustFS fixture. The forward-auth self-call needs local trusted TLS."""

from services.public_entry.evidence_alias import CANONICAL, render


def extend(graph: dict, catalog: dict) -> dict:
    """Append a fixed graph to the private compiled bundle, not a generic middleware translator."""
    render(
        catalog
    )  # Requires the complete pinned RustFS owner and shared alias/SAN ownership.
    http = graph["http"]
    host = CANONICAL
    names = {
        "console": ("/", 100, "rustfs-console-http", 80),
        "outpost": ("/outpost.goauthentik.io/", 200, "authentik-server", 80),
        "evidence": ("/spi/v1/", 150, "rustfs-gateway", 8080),
        "public": ("/public/", 155, "rustfs-public-reader", 80),
    }
    if "middlewares" in http or any(
        host in r["rule"] for r in http["routers"].values()
    ):
        raise ValueError("conflicting RustFS owner")
    routers = {}
    services = {}
    auth = "rustfs-local-auth"
    for key, (path, priority, svc, port) in names.items():
        name = "rustfs-canonical-" + key
        if name in http["routers"] or name in http["services"]:
            raise ValueError("conflicting RustFS owner")
        routers[name] = {
            "entryPoints": ["websecure"],
            "rule": f"Host(`{host}`) && PathPrefix(`{path}`)",
            "priority": priority,
            "service": name,
            "tls": {},
        }
        if key == "console":
            routers[name]["middlewares"] = [auth + "@file"]
        services[name] = {
            "loadBalancer": {
                "passHostHeader": True,
                "servers": [{"url": f"http://{svc}.identity.svc.cluster.local:{port}"}],
            }
        }
    return {
        "http": {
            **http,
            "routers": {**http["routers"], **routers},
            "services": {**http["services"], **services},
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
