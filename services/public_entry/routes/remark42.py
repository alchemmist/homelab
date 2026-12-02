"""Compile the native Remark42 root without exposing the VPN sidecar."""

from ci.quality.closed_root_owners import eligible


def compile_route(objects: list[dict], catalog: dict) -> dict:
    try:
        accepted = eligible(objects, catalog, owner="remark42") and all(
            "deletionTimestamp" not in o["metadata"]
            and o["metadata"].get(
                "namespace",
                "remark42"
                if (o["kind"], o["metadata"]["name"]) == ("Secret", "remark42-env")
                else None,
            )
            == "remark42"
            for o in objects
        )
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError("unsupported Remark42 owner render") from exc
    if not accepted:
        raise ValueError("unsupported Remark42 owner render")
    rule = "Host(`remark42.alchemmist.xyz`) && PathPrefix(`/`)"
    return {
        "http": {
            "routers": {
                "remark42-root": {
                    "entryPoints": ["websecure"],
                    "rule": rule,
                    "priority": len(rule.encode()),
                    "tls": {},
                    "service": "remark42-native",
                }
            },
            "services": {
                "remark42-native": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {"url": "http://remark42.remark42.svc.cluster.local:80"}
                        ],
                    }
                }
            },
        }
    }
