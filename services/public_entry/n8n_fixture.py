"""Private literal-prefix n8n graph; preserves the POST-only edge denial."""

import hashlib
import json

import yaml

from ci.quality.common import command
from ci.quality.public_web_catalog import CATALOG, ROOT
from services.public_entry.route_bundle import n8n_password_deny

HOST = "n8n.socrat.alchemmist.xyz"
DRIFT = "unreviewed n8n release"


def render() -> "dict[str, object]":
    """Render the n8n chart and verify the expected object set and digest.

    Pin the native password guards, private Boardgames webhook deny and
    every machine path.
    """
    values = {
        "botPublishers": {
            "extensions": False,
            "bot-alerts": {
                "enabled": True,
                "run": False,
                "admit": False,
                "volumeName": "pvc-86006375-12a3-41a7-840e-f0eba14d7e57",
            },
            "bot-failures": {
                "enabled": True,
                "run": False,
                "admit": False,
                "volumeName": "pvc-a973df90-9b3d-4604-9687-9befc4c71417",
            },
        }
    }
    app = yaml.safe_load((ROOT / "deploy/argocd/apps/n8n.yaml").read_text())["spec"]
    if (
        app.get("destination")
        != {"namespace": "automation", "server": "https://kubernetes.default.svc"}
        or "sources" in app
        or app.get("source")
        != {
            "repoURL": "https://github.com/alchemmist/homelab.git",
            "targetRevision": "main",
            "path": "charts/n8n",
            "helm": {
                "releaseName": "n8n",
                "valuesObject": values,
                "parameters": [{"name": "ingress.publicWeb", "value": "true"}],
            },
        }
        or yaml.safe_load(CATALOG.read_text())["hosts"]["automation"][HOST]
        != {"dns": "managed", "tlsSourceName": "n8n-public-tls"}
    ):
        raise ValueError(DRIFT)
    docs = list(
        yaml.safe_load_all(
            command(
                [
                    "helm",
                    "template",
                    "n8n",
                    str(ROOT / "charts/n8n"),
                    "-n",
                    "automation",
                    "--values",
                    "-",
                    "--set-string",
                    "ingress.publicWeb=true",
                ],
                stdin=json.dumps(app["source"]["helm"]["valuesObject"]),
            ).stdout
        )
    )
    if (
        hashlib.sha256(json.dumps(docs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        != "5871845cf1023c8d8464383ae5dfe1a7f0c4fa235b02fbfc675e8f908ea4a260"
    ):
        raise ValueError(DRIFT)
    routers = {"n8n-password-deny": n8n_password_deny()}
    for doc in docs:
        if doc["kind"] != "Ingress":
            continue
        for i, path in enumerate(doc["spec"]["rules"][0]["http"]["paths"]):
            matcher = {"Prefix": "PathPrefix", "Exact": "Path"}[path["pathType"]]
            rule = f"Host(`{HOST}`) && {matcher}(`{path['path']}`)"
            name = doc["metadata"]["name"]
            routers[f"{name}-{i}"] = {
                "entryPoints": ["websecure"],
                "rule": rule,
                "tls": {},
                "priority": 200 if name == "n8n-machine-endpoints" else len(rule.encode()),
                "service": "n8n-native",
            }
    return {
        "http": {
            "routers": routers,
            "services": {
                "n8n-native": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [{"url": "http://n8n.automation.svc.cluster.local:80"}],
                    }
                }
            },
        }
    }
