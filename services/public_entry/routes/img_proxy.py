"""File-provider adapter for the reviewed img-proxy nginx entrance only."""

from ci.quality.closed_root_backend import Obj, view
from ci.quality.closed_root_owners import eligible


def _scoped(row: Obj) -> bool:
    meta = view(row["metadata"])
    implicit = (row["kind"], meta["name"]) == ("ConfigMap", "img-proxy-nginx")
    return (
        "deletionTimestamp" not in meta
        and meta.get("namespace", "img-proxy" if implicit else None) == "img-proxy"
    )


def compile_route(objects: list[Obj], catalog: Obj) -> Obj:
    """Reject owner drift before emitting the native whole-root HTTP route.

    The owner guard pins the nginx and VPN configuration together, but the
    upstream is exclusively the nginx Service listener, never the VPN sidecar.
    TLS material remains the entry owner's responsibility.
    """
    try:
        admitted = eligible(objects, catalog, owner="img-proxy") and all(
            _scoped(row) for row in objects
        )
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        message = "Invalid img-proxy owner input"
        raise ValueError(message) from exc
    if not admitted:
        message = "Unsupported img-proxy owner contract"
        raise ValueError(message)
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
                        "servers": [{"url": "http://img-proxy.img-proxy.svc.cluster.local:80"}],
                    }
                }
            },
        }
    }
