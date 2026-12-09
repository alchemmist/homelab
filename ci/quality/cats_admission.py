"""Offline predicate over supplied Cats snapshots; never authorizes sync.

Callers own snapshot freshness and provenance. A passing result is runtime
 evidence, not approval to change ingress admission or the release hold.
"""

from typing import cast

PROBE_PORT = 5173


def evaluate(
    sa: dict[str, object],
    pods: list[dict[str, object]],
    endpoints: list[dict[str, object]],
    application: dict[str, object],
) -> dict[str, object]:
    """Return held/applied evidence from Kubernetes objects and EndpointSlice items.

    All supplied Pods must be Cats backend Pods; endpoints are flattened
    EndpointSlice endpoints. UID matching avoids accepting replacement
    names. API snapshots include the default scheme omitted by Helm
    templates, so probe matching accounts for it.
    """

    def child(holder: dict[str, object], key: str) -> dict[str, object]:
        return cast("dict[str, object]", holder.get(key, {}))

    def listing(holder: dict[str, object], key: str) -> list[dict[str, object]]:
        return cast("list[dict[str, object]]", holder.get(key, []))

    sync = child(child(child(application, "spec"), "syncPolicy"), "automated")
    held = sync.get("enabled") is False
    reasons: list[str] = []
    sa_meta = child(sa, "metadata")
    if sa_meta.get("name") != "cats" or sa.get("automountServiceAccountToken") is not False:
        reasons.append("dedicated tokenless ServiceAccount missing")
    namespace = sa_meta.get("namespace")
    uids: set[object] = set()
    for pod in pods:
        meta = child(pod, "metadata")
        spec = child(pod, "spec")
        uid = meta.get("uid")
        conditions = listing(child(pod, "status"), "conditions")
        ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions)
        volumes = listing(spec, "volumes")
        token = any(
            "serviceAccountToken" in source
            for volume in volumes
            for source in listing(child(volume, "projected"), "sources")
        )
        containers = listing(spec, "containers")
        http = (
            child(child(containers[0], "readinessProbe"), "httpGet") if len(containers) == 1 else {}
        )
        probe = (
            http.get("path") == "/"
            and http.get("port") == PROBE_PORT
            and http.get("scheme", "HTTP") == "HTTP"
            and not http.get("host")
            and not http.get("httpHeaders")
        )
        admissible = (
            bool(uid)
            and uid not in uids
            and bool(namespace)
            and meta.get("namespace") == namespace
            and not meta.get("deletionTimestamp")
            and ready
            and spec.get("serviceAccountName") == "cats"
            and spec.get("automountServiceAccountToken") is False
            and not token
            and probe
        )
        if not admissible:
            reasons.append("Pod lacks tokenless Ready UID and HTTP probe evidence")
        uids.add(uid)
    ready_endpoints = [e for e in endpoints if child(e, "conditions").get("ready") is True]
    refs = [child(e, "targetRef") for e in ready_endpoints]
    refs_ok = (
        uids
        and refs
        and {r.get("uid") for r in refs} == uids
        and all(r.get("kind") == "Pod" and r.get("namespace") == namespace for r in refs)
    )
    if not refs_ok:
        reasons.append("Ready endpoint UIDs do not match supplied Pods")
    return {"held": held, "applied": not reasons, "reasons": reasons, "sync_authorized": False}
