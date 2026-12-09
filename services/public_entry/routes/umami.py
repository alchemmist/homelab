"""Translate the native Umami root without sending analytics or reading credentials."""

import hashlib
import json

from ci.quality.closed_root_backend import Obj, view
from ci.quality.closed_root_owners import eligible

DEPLOYMENT_SHA256 = "ab294888671edc8f6b6c4594bfd93cac3f79262ed3f67f595715ee31adce5911"


UNSUPPORTED = "unsupported Umami owner render"
WORKLOAD_DRIFT = "unreviewed Umami workload"


def compile_route(objects: "list[Obj]", catalog: "Obj") -> "Obj":
    """Preserve the reviewed native HTTPS rule, priority and Service backend.

    DEPLOYMENT_SHA256 above is the SHA-256 of the entire reviewed Helm
    Deployment, sorted compact JSON in UTF-8. Review workload, external
    credential references and PG CA mounts before repinning. The release
    moved onto a dedicated zero-RBAC ServiceAccount: the only added fields
    are the Pod's serviceAccountName and automountServiceAccountToken:
    false. Image, env, envFrom, the pg-ca mount, both /api/heartbeat probes,
    ports and the node pin are unchanged. The only other edit is the
    resources block: the container now requests 10m/384Mi/64Mi and caps
    memory at 768Mi and ephemeral-storage at 1Gi, with CPU requested but
    not capped (removeCpuLimit in ansible/vars/container-resources.yml).
    The rendered Ingress and Service are byte-identical, so the native
    HTTPS rule, priority and backend this route guards still describe the
    same workload. The release also gains a bare umami ServiceAccount
    object, which this pin does not cover — see
    docs/quality/umami-manifest-residuals.md.
    """
    try:
        admitted = eligible(objects, catalog, owner="umami")
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError(UNSUPPORTED) from exc
    if not admitted or any("deletionTimestamp" in view(obj["metadata"]) for obj in objects):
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
