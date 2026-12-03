"""Private NetBird ingress composition; excludes the separate static VPS relay name."""

import hashlib
import json

import yaml

from ci.quality.common import command
from ci.quality.public_web_catalog import CATALOG, ROOT

HOST = "netbird.socrat.alchemmist.xyz"
DRIFT = "unreviewed NetBird ingress or upstream"


def render() -> dict:
    """Use the pinned owner, preserving exact relay precedence and gRPC h2c."""
    spec = yaml.safe_load((ROOT / "deploy/argocd/apps/netbird.yaml").read_text())[
        "spec"
    ]
    if (
        spec.get("source")
        != {
            "repoURL": "https://github.com/alchemmist/homelab.git",
            "targetRevision": "main",
            "path": "charts/netbird",
            "helm": {
                "releaseName": "netbird",
                "parameters": [],
                "valueFiles": ["../../deploy/netbird/values.yaml"],
            },
        }
        or "sources" in spec
        or spec["destination"]
        != {"server": "https://kubernetes.default.svc", "namespace": "netbird-pilot"}
    ):
        raise ValueError(DRIFT)
    pins = yaml.safe_load(CATALOG.read_text())["hosts"]["identity"]
    if pins[HOST] != {"dns": "managed", "tlsSourceName": "netbird-pilot-tls"} or pins[
        "netbird-relay-vps.socrat.alchemmist.xyz"
    ] != {"dns": "static", "route": "fixed-relay"}:
        raise ValueError(DRIFT)
    docs = list(
        yaml.safe_load_all(
            command(
                [
                    "helm",
                    "template",
                    "netbird",
                    str(ROOT / "charts/netbird"),
                    "-n",
                    "netbird-pilot",
                    "-f",
                    str(ROOT / "deploy/netbird/values.yaml"),
                ]
            ).stdout
        )
    )
    if (
        hashlib.sha256(
            json.dumps(docs, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        != "d6a88c960058fcd662beef96b08470ec542aa090972d2d2e2dd2b3c22fb7ae1b"
    ):
        raise ValueError(DRIFT)
    routers = {}
    services = {}
    for doc in docs:
        if doc["kind"] != "Ingress" or doc["metadata"]["name"] == "netbird-relay-vps":
            continue
        for source in doc["spec"]["rules"]:
            if source["host"] != HOST:
                raise ValueError(DRIFT)
            for i, path in enumerate(source["http"]["paths"]):
                b = path["backend"]["service"]
                s = b["name"]
                port = b["port"]["number"]
                scheme = "h2c" if s == "netbird-edge-forwarder-grpc" else "http"
                m = {"Exact": "Path", "Prefix": "PathPrefix"}[path["pathType"]]
                rule = f"Host(`{HOST}`) && {m}(`{path['path']}`)"
                routers[f"{doc['metadata']['name']}-{i}"] = {
                    "rule": rule,
                    "tls": {},
                    "entryPoints": ["websecure"],
                    "priority": int(
                        doc["metadata"]["annotations"][
                            "traefik.ingress.kubernetes.io/router.priority"
                        ]
                    ),
                    "service": s,
                }
                services[s] = {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {"url": f"{scheme}://{s}.identity.svc.cluster.local:{port}"}
                        ],
                    }
                }
    return {"http": {"routers": routers, "services": services}}
