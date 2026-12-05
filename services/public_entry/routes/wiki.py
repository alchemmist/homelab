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
    # The chart used to omit namespace on these six objects; owner_render validates
    # the Argo destination instead. Every object now states the release namespace
    # literally, so the full known render is bound here including runtime config.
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
    # Reviewed digest. Previous value was c7536ee66bc70331879f1c01a779ccbe7d4acf1c
    # 903056581913f8ef0955aa8b; the delta to this one is exactly the resources block
    # added to the require-existing-wiki initContainer (requests cpu 10m / memory
    # 32Mi, limits cpu 100m / memory 128Mi, byte for byte the sibling gate
    # preserve-native-oidc in the same Pod, so the Pod's effective request is
    # unchanged) plus the Deployment checksum/* annotations that hash the chart
    # templates, and nothing else: no image, port, label, other annotation, namespace
    # or replica count moved, and the object set, kinds and names are unchanged.
    # Earlier delta, kept for provenance: metadata.namespace on all six objects, plus
    # the checksum/* annotations hashing the ConfigMap templates added.
    if (
        hashlib.sha256(payload).hexdigest()
        != "20bb35f665d882e01bb67b75ac774f9c7e7e83a9f40c4bae9d6ae6529c15521b"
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
