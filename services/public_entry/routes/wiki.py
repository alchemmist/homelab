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
    # Reviewed digest. Delta from the previous value is exactly the namespace pinning:
    # metadata.namespace on all six objects, plus the three Deployment checksum/*
    # annotations that hash the ConfigMap templates those namespaces were added to
    # (checksum/config, checksum/observer-membership, checksum/static). No other key,
    # value, image, port, label, annotation or replica count moved, and the object
    # set, kinds and names are unchanged.
    if (
        hashlib.sha256(payload).hexdigest()
        != "c7536ee66bc70331879f1c01a779ccbe7d4acf1c903056581913f8ef0955aa8b"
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
