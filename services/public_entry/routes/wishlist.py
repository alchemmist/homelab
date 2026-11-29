"""Translate the reviewed native Wishlist root ingress without changing authentication."""

from ci.quality.closed_root_owners import eligible


def compile_route(objects: list[dict], catalog: dict) -> dict:
    """Fail closed on owner drift; native root ingress has no method restriction."""
    try:
        admitted = eligible(objects, catalog, owner="wishlist")
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise ValueError("unsupported Wishlist owner objects") from exc
    if not admitted:
        raise ValueError("unsupported Wishlist owner objects")
    return {
        "http": {
            "routers": {
                "wishlist-native": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": "Host(`wishlist.alchemmist.xyz`) && PathPrefix(`/`)",
                    "priority": len(
                        "Host(`wishlist.alchemmist.xyz`) && PathPrefix(`/`)".encode()
                    ),
                    "service": "wishlist-native",
                }
            },
            "services": {
                "wishlist-native": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {"url": "http://wishlist.wishlist.svc.cluster.local:80"}
                        ],
                    }
                }
            },
        }
    }
