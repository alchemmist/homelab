"""Offline predicate over supplied Cats snapshots; never authorizes sync.

Callers own snapshot freshness and provenance. A passing result is runtime
 evidence, not approval to change ingress admission or the release hold.
"""


def evaluate(sa, pods, endpoints, application):
    """Return held/applied evidence from Kubernetes objects and EndpointSlice items.

    All supplied Pods must be Cats backend Pods; endpoints are flattened
    EndpointSlice endpoints. UID matching avoids accepting replacement names.
    """
    held = application.get("spec", {}).get("syncPolicy", {}).get("automated", {}).get("enabled") is False
    reasons = []
    if sa.get("metadata", {}).get("name") != "cats" or sa.get("automountServiceAccountToken") is not False:
        reasons.append("dedicated tokenless ServiceAccount missing")
    namespace = sa.get("metadata", {}).get("namespace")
    uids = set()
    for pod in pods:
        meta, spec = pod.get("metadata", {}), pod.get("spec", {})
        uid = meta.get("uid")
        ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in pod.get("status", {}).get("conditions", []))
        containers = spec.get("containers", [])
        token = any("serviceAccountToken" in source for volume in spec.get("volumes", []) for source in volume.get("projected", {}).get("sources", []))
        http = containers[0].get("readinessProbe", {}).get("httpGet", {}) if len(containers) == 1 else {}
        # API snapshots include the default scheme omitted by Helm templates.
        probe = (http.get("path") == "/" and http.get("port") == 5173
                 and http.get("scheme", "HTTP") == "HTTP"
                 and not http.get("host") and not http.get("httpHeaders"))
        if not (uid and uid not in uids and namespace and meta.get("namespace") == namespace and not meta.get("deletionTimestamp") and ready and spec.get("serviceAccountName") == "cats" and spec.get("automountServiceAccountToken") is False and not token and probe):
            reasons.append("Pod lacks tokenless Ready UID and HTTP probe evidence")
        uids.add(uid)
    ready_endpoints = [e for e in endpoints if e.get("conditions", {}).get("ready") is True]
    refs = [e.get("targetRef", {}) for e in ready_endpoints]
    if not uids or not refs or {r.get("uid") for r in refs} != uids or any(r.get("kind") != "Pod" or r.get("namespace") != namespace for r in refs):
        reasons.append("Ready endpoint UIDs do not match supplied Pods")
    return {"held": held, "applied": not reasons, "reasons": reasons, "sync_authorized": False}
