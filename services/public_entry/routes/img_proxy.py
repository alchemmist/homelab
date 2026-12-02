"""File-provider adapter for the reviewed img-proxy nginx entrance only."""

from ci.quality.closed_root_owners import eligible


def compile_route(objects: list[dict], catalog: dict) -> dict:
    """Reject owner drift before emitting the native whole-root HTTP route.

    The owner guard pins the nginx and VPN configuration together, but the
    upstream is exclusively the nginx Service listener, never the VPN sidecar.
    TLS material remains the entry owner's responsibility.
    """
    try:
        admitted = eligible(objects, catalog, owner="img-proxy") and all(
            "deletionTimestamp" not in o["metadata"]
            and o["metadata"].get(
                "namespace",
                "img-proxy"
                if (o["kind"], o["metadata"]["name"])
                == ("ConfigMap", "img-proxy-nginx")
                else None,
            )
            == "img-proxy"
            for o in objects
        )
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise ValueError("Invalid img-proxy owner input") from exc
    if not admitted:
        raise ValueError("Unsupported img-proxy owner contract")
    rule = "Host(`img.alchemmist.xyz`) && PathPrefix(`/`)"
    return {
        "http": {
            "routers": {
                "img_proxy-root": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": rule,
                    "priority": len(rule.encode()),
                    "service": "img_proxy-nginx",
                }
            },
            "services": {
                "img_proxy-nginx": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {"url": "http://img-proxy.img-proxy.svc.cluster.local:80"}
                        ],
                    }
                }
            },
        }
    }
