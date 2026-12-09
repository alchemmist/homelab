"""File-provider translation of the reviewed Format Quorum native root route."""

import hashlib
import json

from ci.quality.closed_root_backend import Obj, plain, view
from ci.quality.closed_root_owners import HOST, eligible


def compile_route(objects: list[Obj], catalog: Obj) -> Obj:
    """Preserve the native all-method Prefix / route, including formatter POSTs.

    Admission comes from the owner validator, not hostname discovery. TLS material
    remains the caller's existing responsibility; this fragment grants none.

    The embedded digest pins the complete Deployment returned by
    owner_render(owner="format-quorum"); recompute it only after reviewing the
    Git/Helm workload diff, using the sorted compact JSON UTF-8 bytes (no
    live/defaulted API fields). The reviewed workload diff was reverted: the
    handoff-gate init container's securityContext.readOnlyRootFilesystem=true
    is removed, returning the render to the digest recorded before 925aef26a
    (verified byte-identical, not assumed). That seal was taken on static
    analysis of `test -s` alone, but
    docs/quality/format-quorum-manifest-residuals.md requires establishing
    every written path and proving "the handoff gate, a real analysis run,
    and a restart all succeed" before sealing. No runtime evidence exists,
    so the finding is open.
    """
    try:
        admitted = eligible(objects, catalog, owner="format-quorum")
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        message = "unsupported Format Quorum owner render"
        raise ValueError(message) from exc
    expected = [
        ("Deployment", "format-quorum"),
        ("Ingress", "format-quorum"),
        ("Service", "format-quorum"),
        ("ServiceAccount", "format-quorum"),
        *(
            ("PersistentVolumeClaim", "format-quorum-" + suffix)
            for suffix in ("clang-versions", "config-history", "tests")
        ),
    ]
    if not admitted or sorted(
        (plain(o["kind"]), plain(view(o["metadata"])["name"])) for o in objects
    ) != sorted(expected):
        message = "unreviewed formatter owner set"
        raise ValueError(message)
    (deployment,) = [o for o in objects if o["kind"] == "Deployment"]
    if view(deployment["metadata"]).get("namespace") != "format-quorum":
        message = "unreviewed formatter owner set"
        raise ValueError(message)
    if (
        hashlib.sha256(
            json.dumps(deployment, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        != "f285adf091035ae63bec5aa09f04c74f0ce9ad55e2e8d9d4d9525256aae76cf9"
    ):
        message = "unsupported Format Quorum owner render"
        raise ValueError(message)
    rule = f"Host(`{HOST}`) && PathPrefix(`/`)"
    return {
        "http": {
            "routers": {
                "format_quorum-web": {
                    "entryPoints": ["websecure"],
                    "rule": rule,
                    "priority": len(rule.encode()),
                    "tls": {},
                    "service": "format_quorum-native",
                }
            },
            "services": {
                "format_quorum-native": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {"url": "http://format-quorum.format-quorum.svc.cluster.local:80"}
                        ],
                    }
                }
            },
        }
    }
