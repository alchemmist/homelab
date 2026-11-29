"""Compile only the reviewed www blog owner; never the shared apex or object routes."""

from ci.quality.closed_root_owners import eligible


def compile_route(objects: list[dict], catalog: dict) -> dict:
    """Return the native all-method root route after complete owner admission.

    This fragment covers www only. TLS material and admission of other owners
    remain the caller's responsibility; this adapter creates no discovery grant.
    """
    try:
        if not eligible(objects, catalog, owner="blog"):
            raise ValueError("blog owner drift")
        if any(o.get("metadata", {}).get("deletionTimestamp") for o in objects):
            raise ValueError("blog owner is deleting")
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("invalid blog owner input") from exc
    return {
        "http": {
            "routers": {
                "blog-www": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": "Host(`www.alchemmist.xyz`) && PathPrefix(`/`)",
                    "priority": len(
                        "Host(`www.alchemmist.xyz`) && PathPrefix(`/`)".encode()
                    ),
                    "service": "blog-native",
                }
            },
            "services": {
                "blog-native": {
                    "loadBalancer": {
                        "servers": [{"url": "http://blog.blog.svc.cluster.local:80"}]
                    }
                }
            },
        }
    }
