"""Translate the two status hosts together; policy stays in the reviewed proxy."""

from ci.quality.closed_status_owner import NS, PROXY, ROUTES, admission


def compile_route(
    objects: list[dict[str, object]], catalog: dict[str, object]
) -> dict[str, object]:
    """Require both native hosts before emitting a shared proxy destination."""
    try:
        admitted = admission(objects, catalog)
    except (KeyError, AttributeError, TypeError) as exc:
        message = "unsupported status owner render"
        raise ValueError(message) from exc
    routers = {}
    for host, (bit, _, _, _) in ROUTES.items():
        if not admitted[bit]:
            message = "incomplete status policy owner"
            raise ValueError(message)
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
                        "servers": [{"url": f"http://{PROXY}.{NS}.svc.cluster.local:80"}],
                    }
                }
            },
        }
    }
