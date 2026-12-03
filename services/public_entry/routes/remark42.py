"""Compile the native Remark42 root without exposing the VPN sidecar."""

from ci.quality.closed_root_backend import Obj, view
from ci.quality.closed_root_owners import eligible

REJECT = "unsupported Remark42 owner render"


def _scoped(row: Obj) -> bool:
    meta = view(row["metadata"])
    implicit = (row["kind"], meta["name"]) == ("Secret", "remark42-env")
    return (
        "deletionTimestamp" not in meta
        and meta.get("namespace", "remark42" if implicit else None) == "remark42"
    )


def compile_route(objects: list[Obj], catalog: Obj) -> Obj:
    """Publish the native application only for the complete scoped owner."""
    try:
        accepted = eligible(objects, catalog, owner="remark42") and all(
            _scoped(row) for row in objects
        )
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError(REJECT) from exc
    if not accepted:
        raise ValueError(REJECT)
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
                        "servers": [{"url": "http://remark42.remark42.svc.cluster.local:80"}],
                    }
                }
            },
        }
    }
