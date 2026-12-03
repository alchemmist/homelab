"""Translate the native Umami root without sending analytics or reading credentials."""

import hashlib
import json

from ci.quality.closed_root_owners import eligible

# SHA-256 of the entire reviewed Helm Deployment, sorted compact JSON in UTF-8.
# Review workload, external credential references and PG CA mounts before repinning.
DEPLOYMENT_SHA256 = "eda930e298d086792b770f601588fac4482bdd1e1d46974d0439a2e1c1bc39c8"


UNSUPPORTED = "unsupported Umami owner render"
WORKLOAD_DRIFT = "unreviewed Umami workload"


def compile_route(objects: list[dict], catalog: dict) -> dict:
    """Preserve the reviewed native HTTPS rule, priority and Service backend."""
    try:
        admitted = eligible(objects, catalog, owner="umami")
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError(UNSUPPORTED) from exc
    if not admitted or any("deletionTimestamp" in obj["metadata"] for obj in objects):
        raise ValueError(UNSUPPORTED)
    (workload,) = [obj for obj in objects if obj["kind"] == "Deployment"]
    encoded = json.dumps(workload, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(encoded).hexdigest() != DEPLOYMENT_SHA256:
        raise ValueError(WORKLOAD_DRIFT)
    rule = "Host(`umami.alchemmist.xyz`) && PathPrefix(`/`)"
    return {
        "http": {
            "routers": {
                "umami-root": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": rule,
                    "priority": len(rule.encode()),
                    "service": "umami-native",
                }
            },
            "services": {
                "umami-native": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [{"url": "http://umami.umami.svc.cluster.local:80"}],
                    }
                }
            },
        }
    }
