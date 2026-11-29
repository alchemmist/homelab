"""File-provider translation of the reviewed Monori frontend owner only."""

from ci.quality.closed_root_owners import eligible


def compile_route(objects: list[dict], catalog: dict) -> dict:
    """Reject owner drift; retain native frontend routing and Host forwarding."""
    try:
        admitted = eligible(objects, catalog, owner="monori")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("unsupported Monori owner observations") from exc
    if not admitted:
        raise ValueError("Monori frontend owner contract not admitted")
    return {
        "http": {
            "routers": {
                "monori-frontend": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": "Host(`monori.alchemmist.xyz`) && PathPrefix(`/`)",
                    "priority": len(
                        "Host(`monori.alchemmist.xyz`) && PathPrefix(`/`)".encode()
                    ),
                    "service": "monori-frontend",
                }
            },
            "services": {
                "monori-frontend": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {"url": "http://monori.monori.svc.cluster.local:80"}
                        ],
                    }
                }
            },
        }
    }
