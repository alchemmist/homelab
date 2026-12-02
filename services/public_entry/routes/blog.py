"""Compile only the reviewed www blog owner; never the shared apex or object routes."""

from ci.quality.closed_root_backend import Obj, view
from ci.quality.closed_root_owners import eligible


def compile_route(objects: list[Obj], catalog: Obj) -> Obj:
    """Return the native all-method root route after complete owner admission.

    This fragment covers www only. TLS material and admission of other owners
    remain the caller's responsibility; this adapter creates no discovery grant.
    """
    try:
        if not eligible(objects, catalog, owner="blog"):
            message = "blog owner drift"
            raise ValueError(message)
        if any(view(o.get("metadata", {})).get("deletionTimestamp") for o in objects):
            message = "blog owner is deleting"
            raise ValueError(message)
    except (KeyError, TypeError, AttributeError) as exc:
        message = "invalid blog owner input"
        raise ValueError(message) from exc
    return {
        "http": {
            "routers": {
                "blog-www": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": "Host(`www.alchemmist.xyz`) && PathPrefix(`/`)",
                    "priority": len(b"Host(`www.alchemmist.xyz`) && PathPrefix(`/`)"),
                    "service": "blog-native",
                }
            },
            "services": {
                "blog-native": {
                    "loadBalancer": {"servers": [{"url": "http://blog.blog.svc.cluster.local:80"}]}
                }
            },
        }
    }
