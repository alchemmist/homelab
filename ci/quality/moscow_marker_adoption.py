"""Read only the named Argo child and private route; never activate or sync."""

import argparse
import json
import re
import subprocess
import sys

NAME = "moscow-ingress-canary"
NS = "vpn-transit"
HOST = "ingress-canary-moscow.alchemmist.xyz"
OFF = f"Host(`{HOST}`) && Path(`/ingress-check`) && Method(`GET`) && !Host(`{HOST}`)"
RESOURCES = {
    ("", "ConfigMap", NAME + "-v1"),
    ("", "Service", NAME),
    ("apps", "Deployment", NAME),
    ("networking.k8s.io", "NetworkPolicy", NAME),
    ("traefik.io", "IngressRoute", NAME),
}


def query(namespace, resource, *selection):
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
    return json.loads(data) if data.strip() else None


def named(namespace, resource):
    return query(namespace, resource, NAME, "--ignore-not-found")


def backend_uid(service, slices, pods):
    """Return the one Ready marker UID, not proof of traffic or rollout ownership."""
    if not service or len(slices["items"]) != 1 or len(pods["items"]) != 1:
        return None
    sm = service["metadata"]
    spec = service["spec"]
    sl = slices["items"][0]
    meta = sl["metadata"]
    pod = pods["items"][0]
    pm = pod["metadata"]
    port = {"name": "http", "protocol": "TCP", "port": 18081}
    if (
        any(m.get("deletionTimestamp") or m.get("namespace") != NS for m in (sm, meta, pm))
        or sm["name"] != NAME
        or not sm.get("uid")
        or spec.get("type") != "ClusterIP"
        or spec.get("selector") != {"app": NAME}
        or spec.get("ports") != [{**port, "port": 80, "targetPort": "http"}]
        or meta.get("labels", {}).get("kubernetes.io/service-name") != NAME
        or not any(
            r.get("kind") == "Service"
            and r.get("apiVersion") == "v1"
            and r.get("controller") is True
            and r.get("name") == NAME
            and r.get("uid") == sm["uid"]
            for r in meta.get("ownerReferences", [])
        )
        or sl.get("ports") != [port]
        or len(sl["endpoints"]) != 1
    ):
        return None
    e = sl["endpoints"][0]
    ref = e.get("targetRef", {})
    if (
        not pm.get("uid")
        or pm.get("labels", {}).get("app") != NAME
        or pod["spec"].get("nodeName") != "socrat-4"
        or pod["status"].get("phase") != "Running"
        or not any(
            c.get("type") == "Ready" and c.get("status") == "True"
            for c in pod["status"].get("conditions", [])
        )
        or e.get("nodeName") != "socrat-4"
        or e["conditions"].get("ready") is not True
        or e["conditions"].get("terminating") is True
        or not pod["status"].get("podIP")
        or e.get("addresses") != [pod["status"]["podIP"]]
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
    return pm["uid"]


def observe(revision, read=named):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("expected a reviewed full Git revision")
    app = read("argocd", "application.argoproj.io")
    if app is None:
        return "child-absent"
    meta = app["metadata"]
    if (
        meta.get("name") != NAME
        or meta.get("namespace") != "argocd"
        or meta.get("deletionTimestamp")
    ):
        return "child-contract-mismatch"
    spec, status = app["spec"], app["status"]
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
        or spec["syncPolicy"].get("automated") != {"prune": False, "selfHeal": True}
    ):
        return "child-contract-mismatch"
    if (
        status["sync"].get("revision") != revision
        or status["sync"].get("status") != "Synced"
        or status["health"].get("status") != "Healthy"
    ):
        return "reconciliation-unconfirmed"
    rows = status["resources"]
    if (
        len(rows) != len(RESOURCES)
        or any(row.get("namespace") != NS or row.get("status") != "Synced" for row in rows)
        or {(r.get("group", ""), r["kind"], r["name"]) for r in rows} != RESOURCES
    ):
        return "inventory-mismatch"
    route = read(NS, "ingressroute.traefik.io")
    if route is None:
        return "route-absent"
    meta = route["metadata"]
    if (
        meta.get("deletionTimestamp")
        or meta.get("namespace") != NS
        or meta.get("name") != NAME
        or meta.get("labels", {}).get("homelab.alchemmist.xyz/moscow-rehearsal") != "true"
        or meta.get("annotations", {}).get("kubernetes.io/ingress.class") != "traefik-moscow"
    ):
        return "route-metadata-mismatch"
    if route["spec"] != {
        "entryPoints": ["web"],
        "routes": [{"kind": "Rule", "match": OFF, "services": [{"name": NAME, "port": 80}]}],
    }:
        return "route-not-reviewed-off-spec"
    return "off-control-plane-observed"


def main():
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
                query(
                    NS,
                    "endpointslices.discovery.k8s.io",
                    "-l",
                    f"kubernetes.io/service-name={NAME}",
                ),
                query(NS, "pods", "-l", f"app={NAME}"),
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
