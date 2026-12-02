"""Translate the two status hosts together; policy stays in the reviewed proxy."""

from ci.quality.closed_status_owner import NS, PROXY, ROUTES, admission


def compile_route(objects: list[dict], catalog: dict) -> dict:
    try:
        admitted = admission(objects, catalog)
    except (KeyError, AttributeError, TypeError) as exc:
        raise ValueError("unsupported status owner render") from exc
    routers = {}
    for host, (bit, _, _, _) in ROUTES.items():
        if not admitted[bit]:
            raise ValueError("incomplete status policy owner")
        rule = f"Host(`{host}`) && PathPrefix(`/`)"
        routers["status-" + bit] = {
            "entryPoints": ["websecure"],
            "tls": {},
            "rule": rule,
            "priority": len(rule.encode()),
            "service": "status-policy",
        }
    return {
        "http": {
            "routers": routers,
            "services": {
                "status-policy": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {"url": f"http://{PROXY}.{NS}.svc.cluster.local:80"}
                        ],
                    }
                }
            },
        }
    }
