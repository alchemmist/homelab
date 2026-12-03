"""File-provider translation of the reviewed Monori frontend owner only."""

from ci.quality.closed_root_backend import Obj
from ci.quality.closed_root_owners import eligible


def compile_route(objects: list[Obj], catalog: Obj) -> Obj:
    """Reject owner drift; retain native frontend routing and Host forwarding."""
    try:
        admitted = eligible(objects, catalog, owner="monori")
    except (KeyError, TypeError, AttributeError) as exc:
        message = "unsupported Monori owner observations"
        raise ValueError(message) from exc
    if not admitted:
        message = "Monori frontend owner contract not admitted"
        raise ValueError(message)
    return {
        "http": {
            "routers": {
                "monori-frontend": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": "Host(`monori.alchemmist.xyz`) && PathPrefix(`/`)",
                    "priority": len(b"Host(`monori.alchemmist.xyz`) && PathPrefix(`/`)"),
                    "service": "monori-frontend",
                }
            },
            "services": {
                "monori-frontend": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [{"url": "http://monori.monori.svc.cluster.local:80"}],
                    }
                }
            },
        }
    }
