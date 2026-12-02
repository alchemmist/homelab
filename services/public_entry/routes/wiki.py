"""Offline adapter for the reviewed anonymous wiki owner (native auth unchanged)."""

import hashlib
import json

from ci.quality.closed_root_backend import Obj, plain, view
from ci.quality.closed_root_owners import eligible


def compile_route(objects: list[Obj], catalog: Obj) -> Obj:
    """Translate only the complete reviewed root; never accept discovered URLs."""
    try:
        accepted = eligible(objects, catalog, owner="wiki-runtime")
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        message = "invalid wiki owner observations"
        raise ValueError(message) from exc
    # The chart omits namespace on these six objects; owner_render validates the
    # Argo destination. Bind the full known render, including runtime config.
    if not accepted or any(
        o.get("kind") not in {"ConfigMap", "Deployment", "Service", "Ingress"} for o in objects
    ):
        message = "unsupported wiki resource"
        raise ValueError(message)
    payload = json.dumps(
        sorted(objects, key=lambda o: (plain(o["kind"]), plain(view(o["metadata"])["name"]))),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    if (
        hashlib.sha256(payload).hexdigest()
        != "afba2e6881e4e8f931ccce55f743222f3b5454f714da8c91928c11b5e54b6b1d"
    ):
        message = "unsupported wiki owner semantics"
        raise ValueError(message)
    rule = "Host(`wiki.socrat.alchemmist.xyz`) && PathPrefix(`/`)"
    return {
        "http": {
            "routers": {
                "wiki-root": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": rule,
                    "priority": len(rule.encode()),
                    "service": "wiki-native",
                }
            },
            "services": {
                "wiki-native": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {"url": "http://wiki-runtime-wiki.wiki.svc.cluster.local:8080"}
                        ],
                    }
                }
            },
        }
    }
