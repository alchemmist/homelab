"""Translate the reviewed native Wishlist root ingress without changing authentication."""

from ci.quality.closed_root_backend import Obj
from ci.quality.closed_root_owners import eligible


def compile_route(objects: list[Obj], catalog: Obj) -> Obj:
    """Fail closed on owner drift; native root ingress has no method restriction."""
    try:
        admitted = eligible(objects, catalog, owner="wishlist")
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        message = "unsupported Wishlist owner objects"
        raise ValueError(message) from exc
    if not admitted:
        message = "unsupported Wishlist owner objects"
        raise ValueError(message)
    host = "Host(`wishlist.alchemmist.xyz`)"
    backend = (
        host
        + " && (Path(`/`) || PathRegexp(`^/(api|login|logout|media|docs|redoc|openapi[.]json)(/|$)`))"
    )
    frontend = host + " && PathPrefix(`/`)"
    routes = {
        "wishlist-native": (backend, "wishlist"),
        "wishlist-frontend": (frontend, "wishlist-frontend"),
    }
    return {
        "http": {
            "routers": {
                name: {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": rule,
                    "priority": len(rule.encode()),
                    "service": name,
                }
                for name, (rule, _) in routes.items()
            },
            "services": {
                name: {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {"url": f"http://{service}.wishlist.svc.cluster.local:80"}
                        ],
                    }
                }
                for name, (_, service) in routes.items()
            },
        }
    }
