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

    The digest pins the exact render produced after the backup CronJob
    image was resolved through the chart image helper (commit ab3701b8d):
    ``image: {{ .Values.image | quote }}`` rendered the values map
    literally ("map[digest:... repository:... tag:...]"), an invalid image
    reference. The one template line now uses ``{{ include "n8n.image" . }}``,
    the same helper every other n8n container uses, producing the
    identical already-verified harbor.socrat.alchemmist.xyz/n8n/n8n@
    sha256:34bb222f... The render delta is exactly that image string; no
    version, digest, replica, port, probe, resource, mount, selector or
    object-set change elsewhere. The owner check pins both native
    password guards and every machine path.
    """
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
