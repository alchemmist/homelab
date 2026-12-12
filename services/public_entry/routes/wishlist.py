"""Translate the reviewed native Wishlist root ingress without changing authentication."""

from ci.quality.closed_root_backend import Obj
from ci.quality.closed_root_owners import WISHLIST_BACKEND_PATHS, eligible

HOST = "wishlist.alchemmist.xyz"
BACKEND = "wishlist-native"
FRONTEND = "wishlist-native-frontend"


def compile_route(objects: list[Obj], catalog: Obj) -> Obj:
    """Fail closed on owner drift; mirror the reviewed stateless-frontend split.

    The reviewed render keeps the API, media and documentation prefixes on
    the stateful backend and sends every other request, including the
    browser bundle, to the stateless frontend Deployment. The frontend
    catch-all router keeps the lower Traefik priority, exactly like the
    reviewed Ingress pair; authentication is not changed here.
    """
    try:
        admitted = eligible(objects, catalog, owner="wishlist")
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        message = "unsupported Wishlist owner objects"
        raise ValueError(message) from exc
    if not admitted:
        message = "unsupported Wishlist owner objects"
        raise ValueError(message)
    backend_rule = (
        f"Host(`{HOST}`) && (Path(`/`)"
        + "".join(f" || PathPrefix(`{path}`)" for path in WISHLIST_BACKEND_PATHS)
        + ")"
    )
    frontend_rule = f"Host(`{HOST}`) && PathPrefix(`/`)"
    request = {"entryPoints": ["websecure"], "tls": {}}
    return {
        "http": {
            "routers": {
                BACKEND: {
                    **request,
                    "rule": backend_rule,
                    "priority": len(backend_rule.encode()),
                    "service": BACKEND,
                },
                FRONTEND: {
                    **request,
                    "rule": frontend_rule,
                    "priority": len(frontend_rule.encode()),
                    "service": FRONTEND,
                },
            },
            "services": {
                BACKEND: {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [{"url": "http://wishlist.wishlist.svc.cluster.local:80"}],
                    }
                },
                FRONTEND: {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {"url": "http://wishlist-frontend.wishlist.svc.cluster.local:80"}
                        ],
                    }
                },
            },
        }
    }
