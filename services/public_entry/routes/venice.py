"""Translate only the reviewed Venice HTTP bridge, never its browser control port."""

from ci.quality.closed_root_owners import eligible

DRIFT = "unreviewed Venice HTTP bridge"


def compile_route(objects: list[dict], catalog: dict) -> dict:
    """Require both pinned workloads, policy, selector, Service and exact Ingress."""
    try:
        if not eligible(objects, catalog, owner="venice-api") or any(
            "deletionTimestamp" in obj["metadata"] for obj in objects
        ):
            raise ValueError(DRIFT)
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError(DRIFT) from exc
    rule = "Host(`venice.socrat.alchemmist.xyz`) && PathPrefix(`/`)"
    return {
        "http": {
            "routers": {
                "venice-root": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": rule,
                    "priority": len(rule.encode()),
                    "service": "venice-bridge",
                }
            },
            "services": {
                "venice-bridge": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {
                                "url": "http://venice-api.venice-api.svc.cluster.local:8080"
                            }
                        ],
                    }
                }
            },
        }
    }
