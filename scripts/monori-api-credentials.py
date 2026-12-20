"""Render a dedicated API leaf and renewable mirror without touching shared jobs."""

import json
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
NAME = "otel-monori-api-credentials"
LEAF = "otel-app-tls-monori-api"
SOURCE = "cattle-monitoring-system"


def resources() -> list[dict[str, Any]]:
    """Reuse the reviewed application templates with a separate service account."""
    result = []
    for suffix in ("pki", "credentials"):
        path = ROOT / f"deploy/monitoring/otel-application-{suffix}.yaml"
        for item in yaml.safe_load_all(path.read_text()):
            if not item or item["metadata"]["namespace"] not in {SOURCE, "monori"}:
                continue
            kind = item["kind"]
            if kind == "Certificate":
                if item["metadata"]["name"] != "otel-app-tls-monori":
                    continue
                item["metadata"]["name"] = LEAF
                item["spec"].update(secretName=LEAF, commonName="otel-app-monori-api")
            else:
                item["metadata"]["name"] = NAME
                scope(item)
            result.append(item)
    return result


def scope(item: dict[str, Any]) -> None:
    """Keep the mirror unable to modify workloads or access other leaves."""
    kind = item["kind"]
    if kind == "Role":
        verbs = ["get"] if item["metadata"]["namespace"] == SOURCE else ["get", "patch"]
        item["rules"] = [
            {"apiGroups": [""], "resources": ["secrets"], "resourceNames": [LEAF], "verbs": verbs}
        ]
    elif kind == "RoleBinding":
        item["roleRef"]["name"] = NAME
        item["subjects"][0]["name"] = NAME
    elif kind == "ConfigMap":
        item["data"]["destinations.json"] = json.dumps(
            [
                {
                    "application": "monori-api",
                    "namespace": "monori",
                    "secret": LEAF,
                    "reloadDeployments": [],
                }
            ]
        )
    elif kind == "CronJob":
        template = item["spec"]["jobTemplate"]["spec"]["template"]
        template["metadata"]["labels"]["app"] = NAME
        pod = template["spec"]
        pod["serviceAccountName"] = NAME
        pod["volumes"][0]["configMap"]["name"] = NAME
        pod["containers"][0]["env"] = [{"name": "OTEL_MIRROR_SCOPE", "value": "monori-api"}]
    elif kind != "ServiceAccount":
        msg = "Unexpected credential template"
        raise ValueError(msg)


if __name__ == "__main__":
    print(yaml.safe_dump_all(resources(), sort_keys=False))
