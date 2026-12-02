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


def named(namespace, resource):
    data = subprocess.check_output(
        [
            "kubectl",
            "--context=Socrat",
            "--request-timeout=12s",
            "-n",
            namespace,
            "get",
            resource,
            NAME,
            "--ignore-not-found",
            "-o",
            "json",
        ],
        timeout=15,
    )
    return json.loads(data) if data.strip() else None


def observe(revision, read=named):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("expected a reviewed full Git revision")
    app = read("argocd", "application.argoproj.io")
    if app is None:
        return "child-absent"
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
    args = parser.parse_args()
    try:
        result = observe(args.revision)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        result = "observation-incomplete"
    print(result)
    return int(result != "off-control-plane-observed")


if __name__ == "__main__":
    sys.exit(main())
