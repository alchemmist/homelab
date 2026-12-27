"""Offline adapter for the reviewed anonymous wiki owner (native auth unchanged)."""

import hashlib
import json

from ci.quality.closed_root_backend import Obj, plain, view
from ci.quality.closed_root_owners import eligible


def compile_route(objects: list[Obj], catalog: Obj) -> Obj:
    """Translate only the complete reviewed root; never accept discovered URLs.

    The chart used to omit namespace on these six objects; owner_render
    validates the Argo destination instead. Every object now states the
    release namespace literally, so the full known render is bound here
    including runtime config.

    The reviewed digest's provenance chain (each step measured, not assumed):
    the base render at a651f1f17 hashed
    6894119aac016d4cd50224be24b733120d7c52bd90f8b603ec8eadfd65916ff0;
    c064b6c7e added metadata.namespace on all six objects (plus the Deployment
    checksum/* annotations hashing the ConfigMap templates) ->
    c7536ee66bc70331879f1c01a779ccbe7d4acf1c903056581913f8ef0955aa8b; a
    subsequent commit added only the resources block on the
    require-existing-wiki initContainer (requests cpu 10m / memory 32Mi,
    limits cpu 100m / memory 128Mi, byte for byte the sibling
    preserve-native-oidc gate in the same Pod, so the Pod's effective request
    is unchanged) plus the checksum/* annotations -> the value checked below.
    No image, port, label, other annotation or replica count moved, and the
    object set, kinds and names are unchanged at every step.
    """
    try:
        accepted = eligible(objects, catalog, owner="wiki-runtime")
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        message = "invalid wiki owner observations"
        raise ValueError(message) from exc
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
        != "df3fb3c1b22b6545bf14497a4a1eedc79e3999f7b9da0c14e77605cc05b85bb5"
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
