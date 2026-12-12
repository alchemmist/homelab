"""Translate the reviewed native Wishlist root ingress without changing authentication."""

from ci.quality.closed_root_backend import Obj
from ci.quality.closed_root_owners import eligible

HOST = "wishlist.alchemmist.xyz"
BACKEND_RULE = f"Host(`{HOST}`) && PathPrefix(`/`)"


def compile_route(objects: list[Obj], catalog: Obj) -> Obj:
    """Fail closed on owner drift; native root ingress has no method restriction.

    The reviewed backend Ingress admits the host catch-all, so the closed router
    keeps the identical catch-all rule.  The unlabelled frontend split serves
    every other path from the static frontend, and admission pins its exact
    shape, so the closed router and the reviewed matchers cannot drift apart.
    """
    try:
        admitted = eligible(objects, catalog, owner="wishlist")
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        message = "unsupported Wishlist owner objects"
        raise ValueError(message) from exc
    if not admitted:
        message = "unsupported Wishlist owner objects"
        raise ValueError(message)
    return {
        "http": {
            "routers": {
                "wishlist-native": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": BACKEND_RULE,
                    "priority": len(BACKEND_RULE.encode()),
                    "service": "wishlist-native",
                }
            },
            "services": {
                "wishlist-native": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [{"url": "http://wishlist.wishlist.svc.cluster.local:80"}],
                    }
                }
            },
        }
    }
