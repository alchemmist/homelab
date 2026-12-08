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
    """Pin the owner, including both native password guards and every machine path."""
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
                    "--set-string",
                    "ingress.publicWeb=true",
                ]
            ).stdout
        )
    )
    if (
        hashlib.sha256(
            json.dumps(docs, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        # The preceding b48d2162 pin included the backup CronJob image-helper
        # repair (ab3701b8d); that image is unchanged. This render changes only
        # the main container memory request (256Mi to 512Mi) and limit (1Gi to 2Gi).
        != "5e1f726a4757ae3697d352f5543759aef6cea32d7f8ef2b23b73f30e767043c6"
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
                "priority": 200
                if name == "n8n-machine-endpoints"
                else len(rule.encode()),
                "service": "n8n-native",
            }
    return {
        "http": {
            "routers": routers,
            "services": {
                "n8n-native": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {"url": "http://n8n.automation.svc.cluster.local:80"}
                        ],
                    }
                }
            },
        }
    }
