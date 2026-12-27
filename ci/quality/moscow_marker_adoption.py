"""Read only the named Argo child and private route; never activate or sync."""

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable
from typing import cast

NAME = "moscow-ingress-canary"
NS = "vpn-transit"
HOST = "ingress-canary-moscow.alchemmist.xyz"
OFF = f"Host(`{HOST}`) && Path(`/ingress-check`) && Method(`GET`) && !Host(`{HOST}`)"

JsonObject = dict[str, object]


def object_row(value: object) -> JsonObject:
    """Narrow one decoded JSON object to its dict shape."""
    return cast("JsonObject", value)


def object_rows(value: object) -> list[JsonObject]:
    """Narrow one decoded JSON array to its list-of-dict shape."""
    return cast("list[JsonObject]", value)


RESOURCES = {
    ("", "ConfigMap", NAME + "-v1"),
    ("", "Service", NAME),
    ("apps", "Deployment", NAME),
    ("networking.k8s.io", "NetworkPolicy", NAME),
    ("traefik.io", "IngressRoute", NAME),
}


def query(namespace: str, resource: str, *selection: str) -> JsonObject | None:
    """Read one reviewed resource manifest through the fixed kubectl argv."""
    data = subprocess.check_output(
        [
            "kubectl",
            "--context=Socrat",
            "--request-timeout=12s",
            "-n",
            namespace,
            "get",
            resource,
            *selection,
            "-o",
            "json",
        ],
        timeout=15,
    )
    return cast("JsonObject | None", json.loads(data)) if data.strip() else None


def named(namespace: str, resource: str) -> JsonObject | None:
    """Read the named child resource, tolerating an absent manifest."""
    return query(namespace, resource, NAME, "--ignore-not-found")


def backend_uid(service: JsonObject | None, slices: JsonObject, pods: JsonObject) -> str | None:
    """Return the one Ready marker UID, not proof of traffic or rollout ownership."""
    slice_items = object_rows(slices["items"])
    pod_items = object_rows(pods["items"])
    if not service or len(slice_items) != 1 or len(pod_items) != 1:
        return None
    sm = object_row(service["metadata"])
    spec = object_row(service["spec"])
    sl = slice_items[0]
    meta = object_row(sl["metadata"])
    pod = pod_items[0]
    pm = object_row(pod["metadata"])
    port = {"name": "http", "protocol": "TCP", "port": 18081}
    if (
        any(m.get("deletionTimestamp") or m.get("namespace") != NS for m in (sm, meta, pm))
        or sm.get("name") != NAME
        or not sm.get("uid")
        or spec.get("type") != "ClusterIP"
        or spec.get("selector") != {"app": NAME}
        or spec.get("ports") != [{**port, "port": 80, "targetPort": "http"}]
        or object_row(meta.get("labels", {})).get("kubernetes.io/service-name") != NAME
        or not any(
            r.get("kind") == "Service"
            and r.get("apiVersion") == "v1"
            and r.get("controller") is True
            and r.get("name") == NAME
            and r.get("uid") == sm["uid"]
            for r in object_rows(meta.get("ownerReferences", []))
        )
        or sl.get("ports") != [port]
        or len(object_rows(sl["endpoints"])) != 1
    ):
        return None
    e = object_rows(sl["endpoints"])[0]
    ref = object_row(e.get("targetRef", {}))
    pod_spec = object_row(pod["spec"])
    pod_status = object_row(pod["status"])
    endpoint_conditions = object_row(e["conditions"])
    if (
        not pm.get("uid")
        or object_row(pm.get("labels", {})).get("app") != NAME
        or pod_spec.get("nodeName") != "socrat-4"
        or pod_status.get("phase") != "Running"
        or not any(
            c.get("type") == "Ready" and c.get("status") == "True"
            for c in object_rows(pod_status.get("conditions", []))
        )
        or e.get("nodeName") != "socrat-4"
        or endpoint_conditions.get("ready") is not True
        or endpoint_conditions.get("terminating") is True
        or not pod_status.get("podIP")
        or e.get("addresses") != [pod_status["podIP"]]
        or any(
            ref.get(k) != v
            for k, v in {
                "kind": "Pod",
                "namespace": NS,
                "name": pm["name"],
                "uid": pm["uid"],
            }.items()
        )
    ):
        return None
    return cast("str", pm["uid"])


Read = Callable[[str, str], "JsonObject | None"]


def observe(revision: str, read: Read = named) -> str:
    """Classify the rehearsal child: absent, mismatched, unconfirmed or observed."""
    bad_revision = "expected a reviewed full Git revision"
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError(bad_revision)
    app = read("argocd", "application.argoproj.io")
    if app is None:
        return "child-absent"
    mismatch = _contract_mismatch(app, revision)
    if mismatch is not None:
        return mismatch
    route = read(NS, "ingressroute.traefik.io")
    if route is None:
        return "route-absent"
    return _route_verdict(route)


def _contract_mismatch(app: JsonObject, revision: str) -> str | None:
    """Report the first contract breach in the child application, if any."""
    meta = object_row(app["metadata"])
    if (
        meta.get("name") != NAME
        or meta.get("namespace") != "argocd"
        or meta.get("deletionTimestamp")
    ):
        return "child-contract-mismatch"
    spec, status = object_row(app["spec"]), object_row(app["status"])
    source = {
        "repoURL": "https://github.com/alchemmist/homelab.git",
        "targetRevision": "main",
        "path": "deploy/moscow-ingress-canary",
    }
    if (
        spec.get("source") != source
        or "sources" in spec
        or spec["destination"] != {"namespace": NS, "server": "https://kubernetes.default.svc"}
        or spec.get("project") != "default"
        or object_row(spec["syncPolicy"]).get("automated") != {"prune": False, "selfHeal": True}
    ):
        return "child-contract-mismatch"
    sync = object_row(status["sync"])
    if (
        sync.get("revision") != revision
        or sync.get("status") != "Synced"
        or object_row(status["health"]).get("status") != "Healthy"
    ):
        return "reconciliation-unconfirmed"
    rows = object_rows(status["resources"])
    if (
        len(rows) != len(RESOURCES)
        or any(row.get("namespace") != NS or row.get("status") != "Synced" for row in rows)
        or {(r.get("group", ""), r["kind"], r["name"]) for r in rows} != RESOURCES
    ):
        return "inventory-mismatch"
    return None


def _route_verdict(route: JsonObject) -> str:
    """Classify the published route metadata and its reviewed off-spec share."""
    meta = object_row(route["metadata"])
    if (
        meta.get("deletionTimestamp")
        or meta.get("namespace") != NS
        or meta.get("name") != NAME
        or object_row(meta.get("labels", {})).get("homelab.alchemmist.xyz/moscow-rehearsal")
        != "true"
        or object_row(meta.get("annotations", {})).get("kubernetes.io/ingress.class")
        != "traefik-moscow"
    ):
        return "route-metadata-mismatch"
    if route["spec"] != {
        "entryPoints": ["web"],
        "routes": [{"kind": "Rule", "match": OFF, "services": [{"name": NAME, "port": 80}]}],
    }:
        return "route-not-reviewed-off-spec"
    return "off-control-plane-observed"


def main() -> int:
    """Emit one verdict line and return 0 only for fully observed off states."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", help="full independently reviewed main commit expected in Argo")
    parser.add_argument(
        "--backend",
        action="store_true",
        help="also bind the Ready EndpointSlice to its live marker Pod",
    )
    args = parser.parse_args()
    try:
        result = observe(args.revision)
        if args.backend and result == "off-control-plane-observed":
            uid = backend_uid(
                named(NS, "service"),
                cast(
                    "JsonObject",
                    query(
                        NS,
                        "endpointslices.discovery.k8s.io",
                        "-l",
                        f"kubernetes.io/service-name={NAME}",
                    ),
                ),
                cast("JsonObject", query(NS, "pods", "-l", f"app={NAME}")),
            )
            result = "backend-unconfirmed" if not uid else "off-control-plane-ready-backend " + uid
    except (ValueError, KeyError, TypeError, AttributeError):
        result = "observation-contract-invalid"
    except (OSError, subprocess.SubprocessError):
        result = "observation-incomplete"
    print(result)
    accepted = result == "off-control-plane-observed" or result.startswith(
        "off-control-plane-ready-backend "
    )
    return 0 if accepted else 1


if __name__ == "__main__":
    sys.exit(main())
